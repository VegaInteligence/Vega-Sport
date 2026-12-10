"""The CloudFormation templates of infra/aws as Python data, and IAM's evaluation of their policies, without PyYAML.

The suites install backend/requirements.txt only (no YAML library: backend/ci/python_suites.py). The text helpers of
test_deploy_grants.py read the `- Sid:` statements of deploy-roles.yaml and keep a condition as its text; the IAM tests
of the stacks' roles need more: statements without a Sid, Resource lists made of !If and !GetAtt, conditions written as
blocks. This module reads the YAML the templates are written in, and that only: block mappings and sequences, flow
collections over one or several lines, plain and quoted scalars, literal and folded block scalars, comments, and the
short forms of the intrinsic functions (!Ref, !Sub, !GetAtt, !If, ...), given in their long form ({"Ref": ...},
{"Fn::Sub": ...}). Anything else (an anchor, an alias, a tag it does not know, a second document, a line it cannot
place) raises ValueError: a test never reads less than a template says. test_workload_boundary.py compares what it reads
with PyYAML's reading of every template, where PyYAML is installed (not in CI).

Stack resolves what a policy names as deployed (parameters, !Ref, !GetAtt, !Sub, !ImportValue; a role's name as
CloudFormation draws it), and allowed() evaluates statements as IAM does: an explicit Deny wins, then an Allow, else
the request is refused; actions match without case, resources and condition values with IAM's wildcards (* and ?).
"""
import functools
import itertools
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[2]
AWS = ROOT / "infra/aws"
ACCOUNT = "361769570630"
REGION = "us-east-2"
BOUNDARY_ARN = f"arn:aws:iam::{ACCOUNT}:policy/vega-v2-workload-boundary"

# --- the reader --------------------------------------------------------------------------------------------------------

FUNCTIONS = ("And", "Base64", "Cidr", "Equals", "FindInMap", "GetAZs", "GetAtt", "If", "ImportValue", "Join", "Length",
             "Not", "Or", "Select", "Split", "Sub", "ToJsonString", "Transform")


class Plain(str):
    """A plain (unquoted) scalar, as written: YAML would read some of them as numbers or booleans."""


def tagged(tag, value):
    if tag == "Ref":
        return {"Ref": value}
    if tag == "Condition":
        return {"Condition": value}
    if tag == "GetAtt" and isinstance(value, str):
        name, _, attribute = value.partition(".")
        return {"Fn::GetAtt": [Plain(name), Plain(attribute)]}
    if tag in FUNCTIONS:
        return {"Fn::" + tag: value}
    raise ValueError(f"unknown tag !{tag}")


class Reader:
    def __init__(self, text):
        if "\t" in text:
            raise ValueError("a tab in the template")
        self.text = text
        self.lines = text.split("\n")
        self.starts, offset = [], 0
        for line in self.lines:
            self.starts.append(offset)
            offset += len(line) + 1
        self.i = 0

    # --- lines
    @staticmethod
    def indent(line):
        return len(line) - len(line.lstrip(" "))

    def skip_blank(self):
        while self.i < len(self.lines) and (not self.lines[self.i].strip() or self.lines[self.i].lstrip().startswith("#")):
            self.i += 1

    def line_of(self, pos):
        low, high = 0, len(self.starts) - 1
        while low < high:
            mid = (low + high + 1) // 2
            if self.starts[mid] <= pos:
                low = mid
            else:
                high = mid - 1
        return low

    def end_line(self, pos):
        """After an inline node ending at `pos`: the rest of its line is blank or a comment; the next line is read next."""
        line = self.line_of(pos)
        rest = self.text[pos: self.starts[line] + len(self.lines[line])]
        if rest.strip() and not re.match(r"\s+#", rest):
            raise ValueError(f"line {line + 1}: unexpected {rest.strip()!r}")
        self.i = line + 1

    # --- inline nodes (flow context), read on the whole text from a position
    def skip_space(self, pos):
        text = self.text
        while pos < len(text):
            if text[pos] in " \n":
                pos += 1
            elif text[pos] == "#" and (pos == 0 or text[pos - 1] in " \n"):
                while pos < len(text) and text[pos] != "\n":
                    pos += 1
            else:
                break
        return pos

    def quoted(self, pos):
        text, quote, out, pos = self.text, self.text[pos], [], pos + 1
        while True:
            if pos >= len(text):
                raise ValueError("an unclosed quoted scalar")
            c = text[pos]
            if quote == "'" and c == "'":
                if text[pos + 1: pos + 2] == "'":
                    out.append("'")
                    pos += 2
                    continue
                return "".join(out), pos + 1
            if quote == '"' and c == '"':
                return "".join(out), pos + 1
            if quote == '"' and c == "\\":
                escape = text[pos + 1]
                if escape == "\n":
                    pos += 2
                    while text[pos] == " ":
                        pos += 1
                    continue
                if escape == "u":
                    out.append(chr(int(text[pos + 2: pos + 6], 16)))
                    pos += 6
                    continue
                out.append({"n": "\n", "t": "\t", '"': '"', "\\": "\\", "/": "/", " ": " ", "0": "\0"}[escape])
                pos += 2
                continue
            if c == "\n":  # a line break folds into a space, an empty line into a newline
                while out and out[-1] == " ":
                    out.pop()
                pos += 1
                breaks = 0
                while True:
                    while pos < len(text) and text[pos] == " ":
                        pos += 1
                    if pos < len(text) and text[pos] == "\n":
                        breaks += 1
                        pos += 1
                        continue
                    break
                out.append("\n" * breaks if breaks else " ")
                continue
            out.append(c)
            pos += 1

    def flow(self, pos):
        """One node of flow context at `pos`: (value, position after it)."""
        text = self.text
        pos = self.skip_space(pos)
        c = text[pos: pos + 1]
        if c == "[":
            items, pos = [], self.skip_space(pos + 1)
            while text[pos] != "]":
                item, pos = self.flow(pos)
                items.append(item)
                pos = self.skip_space(pos)
                if text[pos] == ",":
                    pos = self.skip_space(pos + 1)
                elif text[pos] != "]":
                    raise ValueError(f"line {self.line_of(pos) + 1}: expected , or ] in a flow sequence")
            return items, pos + 1
        if c == "{":
            mapping, pos = {}, self.skip_space(pos + 1)
            while text[pos] != "}":
                key, pos = self.flow(pos)
                pos = self.skip_space(pos)
                if text[pos] != ":":
                    raise ValueError(f"line {self.line_of(pos) + 1}: expected : in a flow mapping")
                value, pos = self.flow(pos + 1)
                if key in mapping:
                    raise ValueError(f"line {self.line_of(pos) + 1}: key {key} twice")
                mapping[str(key)] = value
                pos = self.skip_space(pos)
                if text[pos] == ",":
                    pos = self.skip_space(pos + 1)
                elif text[pos] != "}":
                    raise ValueError(f"line {self.line_of(pos) + 1}: expected , or }} in a flow mapping")
            return mapping, pos + 1
        if c in ("'", '"'):
            return self.quoted(pos)
        if c == "!":
            tag = re.match(r"!([A-Za-z]+)", text[pos:])
            if not tag or text[pos + len(tag[0]): pos + len(tag[0]) + 1] not in (" ", "\n"):
                raise ValueError(f"line {self.line_of(pos) + 1}: a tag without a value")
            value, end = self.flow(pos + len(tag[0]))
            return tagged(tag[1], value), end
        if c in ("&", "*", "|", ">", "%", "@", "`", "?", "]", "}", ",", ""):
            raise ValueError(f"line {self.line_of(pos) + 1}: {c!r} is not read here")
        end = pos
        while end < len(text):
            ch = text[end]
            if ch in ",[]{}\n" or (ch == ":" and text[end + 1: end + 2] in (" ", "\n", ",", "}", "]")) \
                    or (ch == "#" and text[end - 1] == " "):
                break
            end += 1
        return Plain(text[pos:end].rstrip()), end

    # --- block context
    def key(self, content):
        """(key, column of what follows the colon) of a mapping entry, else None."""
        if content[:1] in ("'", '"'):
            start = self.starts[self.i] + len(self.lines[self.i]) - len(content)
            value, end = self.quoted(start)
            if self.line_of(end - 1) != self.i:
                return None
            after = self.text[end: self.starts[self.i] + len(self.lines[self.i])]
            colon = re.match(r" *:( |$)", after)
            return (value, end - self.starts[self.i] + colon.end()) if colon else None
        if not content or content[0] in "[{!&*|>%@`#?-":
            return None
        colon = re.search(r":( |$)", content)
        if not colon or " #" in content[:colon.start()]:
            return None
        column = len(self.lines[self.i]) - len(content)
        return Plain(content[:colon.start()].rstrip()), column + colon.end()

    def block_scalar(self, indicator, parent):
        style = indicator[0]
        chomp = "-" if "-" in indicator else "+" if "+" in indicator else ""
        digits = re.search(r"[1-9]", indicator)
        self.i += 1
        body = []
        width = parent + int(digits[0]) if digits else None
        while self.i < len(self.lines):
            line = self.lines[self.i]
            if line.strip():
                if width is None:
                    width = self.indent(line)
                    if width <= parent:
                        break
                if self.indent(line) < width:
                    break
                body.append(line[width:])
            else:
                body.append("")
            self.i += 1
        trailing = 0
        while body and body[-1] == "":
            body.pop()
            trailing += 1
        if style == "|":
            text = "\n".join(body)
        else:  # folded: a break between two lines of text is a space, k empty lines are k breaks; more-indented lines keep theirs
            out, pending, last = [], 0, None
            for line in body:
                if line == "":
                    pending += 1
                    continue
                kind = "more" if line.startswith(" ") else "text"
                if last is None:
                    out.append("\n" * pending)
                elif last == kind == "text":
                    out.append("\n" * pending if pending else " ")
                else:
                    out.append("\n" * (pending + 1))
                out.append(line)
                pending, last = 0, kind
            text = "".join(out)
        if not body:
            return "" if chomp != "+" else "\n" * trailing
        return text + {"-": "", "": "\n", "+": "\n" * (trailing + 1)}[chomp]

    def value(self, column, parent):
        """The value of an entry or an item whose text starts at `column` of the current line; `parent`: its indent."""
        line = self.lines[self.i]
        rest = line[column:].strip()
        if not rest or rest.startswith("#"):
            self.i += 1
            self.skip_blank()
            if self.i < len(self.lines):
                below = self.indent(self.lines[self.i])
                if below > parent or (below == parent and self.lines[self.i][below:].startswith("- ")):
                    return self.node(below)
            return None
        start = self.starts[self.i] + len(line) - len(line[column:].lstrip())
        if rest[0] == "!":
            tag = re.match(r"!([A-Za-z]+)", rest)
            after = rest[len(tag[0]):] if tag else ""
            if not tag or after[:1] not in ("", " "):
                raise ValueError(f"line {self.i + 1}: tag {rest.split()[0]} is not read here")
            if not after.strip() or after.strip().startswith("#"):
                self.i += 1
                self.skip_blank()
                return tagged(tag[1], self.node(self.indent(self.lines[self.i])))
            if after.strip()[0] in "|>":
                return tagged(tag[1], self.block_scalar(after.strip().split()[0], parent))
            value, end = self.flow(start + len(tag[0]))
            self.end_line(end)
            return tagged(tag[1], value)
        if rest[0] in "|>":
            return self.block_scalar(rest.split()[0], parent)
        if rest[0] in "[{'\"":
            value, end = self.flow(start)
            self.end_line(end)
            return value
        if rest[0] in "&*%@`":
            raise ValueError(f"line {self.i + 1}: {rest[0]!r} is not read here")
        words = [re.split(r"\s+#", rest)[0].rstrip()]
        self.i += 1
        while self.i < len(self.lines) and self.lines[self.i].strip() and self.indent(self.lines[self.i]) > parent \
                and not self.lines[self.i].lstrip().startswith("#"):
            word = re.split(r"\s+#", self.lines[self.i].strip())[0]
            if re.search(r":( |$)", word):  # a plain scalar never holds ': ' (YAML reads a misplaced entry)
                raise ValueError(f"line {self.i + 1}: an entry indented under a scalar")
            words.append(word)
            self.i += 1
        return Plain(" ".join(words))

    def mapping(self, indent, first=None):
        found = {}
        while True:
            if first is None:
                self.skip_blank()
                if self.i >= len(self.lines) or self.indent(self.lines[self.i]) < indent:
                    return found
                if self.indent(self.lines[self.i]) > indent:
                    raise ValueError(f"line {self.i + 1}: indented more than its mapping")
                content = self.lines[self.i][indent:]
            else:
                content, first = first, None
            entry = self.key(content)
            if not entry:
                if content.startswith("- "):
                    return found
                raise ValueError(f"line {self.i + 1}: not a mapping entry: {content!r}")
            name, column = entry
            if str(name) in found:
                raise ValueError(f"line {self.i + 1}: key {name} twice")
            found[str(name)] = self.value(column, indent)

    def sequence(self, indent):
        items = []
        while True:
            self.skip_blank()
            if self.i >= len(self.lines) or self.indent(self.lines[self.i]) != indent:
                return items
            line = self.lines[self.i]
            if not (line[indent:].startswith("- ") or line[indent:] == "-"):
                return items
            column = indent + 1 + (len(line[indent + 1:]) - len(line[indent + 1:].lstrip(" ")))
            content = line[column:]
            if self.key(content):
                items.append(self.mapping(column, first=content))
            else:
                items.append(self.value(column, indent))

    def node(self, indent):
        self.skip_blank()
        content = self.lines[self.i][indent:]
        if content.startswith("- ") or content == "-":
            return self.sequence(indent)
        if self.key(content):
            return self.mapping(indent)
        return self.value(indent, indent - 1)

    def document(self):
        self.skip_blank()
        if any(line.startswith(("---", "...")) for line in self.lines):
            raise ValueError("documents are not read here")
        found = self.node(0)
        self.skip_blank()
        if self.i < len(self.lines):
            raise ValueError(f"line {self.i + 1}: not read")
        return found


def load(text):
    try:
        return Reader(text).document()
    except IndexError as error:  # a flow collection or a quoted scalar the text ends in
        raise ValueError(f"an unclosed node: {error}") from error


def template(name):
    return load((AWS / name).read_text())


# --- what a template's policies name, as deployed --------------------------------------------------------------------

def intrinsic(node):
    return isinstance(node, dict) and len(node) == 1 and next(iter(node)) in ("Ref", "Condition") or \
        isinstance(node, dict) and len(node) == 1 and next(iter(node)).startswith("Fn::")


class Stack:
    """One template deployed as `name` in `region`: its parameters (deployed values over the template's defaults), the
    names CloudFormation gives its resources, the exports it imports. resolve() gives every value a node may take: both
    branches of an !If, none for AWS::NoValue. A reference it cannot name raises: the test names it here first."""

    def __init__(self, file, name, parameters=None, imports=None, region=REGION):
        self.file, self.name, self.region = file, name, region
        self.doc = template(file)
        self.resources = self.doc["Resources"]
        self.parameters = {k: str(v.get("Default", "")) for k, v in (self.doc.get("Parameters") or {}).items()}
        self.parameters.update(parameters or {})
        self.imports = imports or {}

    def physical(self, logical):
        """A resource's name (what !Ref gives) and its attributes (what !GetAtt gives)."""
        resource = self.resources[logical]
        kind, props = resource["Type"], resource.get("Properties") or {}
        one = lambda key: self.one(props[key])  # noqa: E731
        here = f"{self.region}:{ACCOUNT}"
        if kind == "AWS::IAM::Role":
            # CloudFormation draws <stack>-<logical id>-<12 random characters> when RoleName is not given.
            role = one("RoleName") if "RoleName" in props else f"{self.name}-{logical}-A1B2C3D4E5F6"[:64]
            return role, {"Arn": f"arn:aws:iam::{ACCOUNT}:role/{role}"}
        if kind == "AWS::Logs::LogGroup":
            group = one("LogGroupName")
            return group, {"Arn": f"arn:aws:logs:{here}:log-group:{group}:*"}
        if kind == "AWS::S3::Bucket":
            bucket = one("BucketName")
            return bucket, {"Arn": f"arn:aws:s3:::{bucket}"}
        if kind == "AWS::DynamoDB::Table":
            table = one("TableName")
            return table, {"Arn": f"arn:aws:dynamodb:{here}:table/{table}"}
        if kind == "AWS::ECS::Cluster":
            cluster = one("ClusterName")
            return cluster, {"Arn": f"arn:aws:ecs:{here}:cluster/{cluster}"}
        if kind == "AWS::Lambda::Function":
            function = one("FunctionName")
            return function, {"Arn": f"arn:aws:lambda:{here}:function:{function}"}
        if kind == "AWS::ECS::TaskDefinition":
            return f"arn:aws:ecs:{here}:task-definition/{one('Family')}:1", {}
        if kind == "AWS::IAM::ManagedPolicy":
            arn = f"arn:aws:iam::{ACCOUNT}:policy/{one('ManagedPolicyName')}"
            return arn, {"PolicyArn": arn}
        if kind == "AWS::AppSync::Api":
            return "abcdefghijklmnopqrstuvwxyz", {"ApiArn": f"arn:aws:appsync:{here}:apis/abcdefghijklmnopqrstuvwxyz",
                                                  "ApiId": "abcdefghijklmnopqrstuvwxyz"}
        raise KeyError(f"{self.file}: the deployed name of {logical} ({kind}) is not known here")

    def reference(self, name):
        pseudo = {"AWS::Partition": "aws", "AWS::Region": self.region, "AWS::AccountId": ACCOUNT, "AWS::StackName": self.name,
                  "AWS::URLSuffix": "amazonaws.com"}
        if name in pseudo:
            return pseudo[name]
        if name in self.parameters:
            return self.parameters[name]
        if name in self.resources:
            return self.physical(name)[0]
        raise KeyError(f"{self.file}: !Ref {name} is not known here")

    def attribute(self, logical, attribute):
        attributes = self.physical(logical)[1]
        if attribute not in attributes:
            raise KeyError(f"{self.file}: !GetAtt {logical}.{attribute} is not known here")
        return attributes[attribute]

    def one(self, node):
        values = list(dict.fromkeys(v for v in self.resolve(node) if isinstance(v, str)))
        if len(values) != 1:
            raise ValueError(f"{self.file}: {node!r} takes {values!r}, not one value")
        return values[0]

    def render(self, node):
        """`node` as CloudFormation hands it to the service: each intrinsic replaced by its one value."""
        if isinstance(node, list):
            return [value for item in node for value in (self.resolve(item) if intrinsic(item) else [self.render(item)])]
        if isinstance(node, dict):
            return self.one(node) if intrinsic(node) else {str(k): self.render(v) for k, v in node.items()}
        return str(node)

    def resolve(self, node):
        """Every value `node` may take, as a list (a list node: the values of its items, in order)."""
        if isinstance(node, str):
            return [str(node)]
        if isinstance(node, list):
            return [value for item in node for value in self.resolve(item)]
        if not isinstance(node, dict):
            return [node]
        if len(node) == 1:
            (fn, arg), = node.items()
            if fn == "Ref":
                return [] if arg == "AWS::NoValue" else [self.reference(str(arg))]
            if fn == "Fn::GetAtt":
                return [self.attribute(str(arg[0]), str(arg[1]))]
            if fn == "Fn::ImportValue":
                name = self.one(arg)
                if name not in self.imports:
                    raise KeyError(f"{self.file}: !ImportValue {name} is not known here")
                return [self.imports[name]]
            if fn == "Fn::If":
                return self.resolve(arg[1]) + self.resolve(arg[2])
            if fn == "Fn::Join":
                return [str(arg[0]).join(self.one(part) for part in arg[1])]
            if fn == "Fn::Sub":
                text, variables = (arg, {}) if isinstance(arg, str) else (arg[0], arg[1])
                names = list(variables)
                found = []
                for chosen in itertools.product(*(dict.fromkeys(self.resolve(variables[n])) for n in names)):
                    extra = dict(zip(names, chosen))

                    def value(match):
                        inner = match[1]
                        if inner.startswith("!"):
                            return "${" + inner[1:] + "}"
                        if inner in extra:
                            return extra[inner]
                        if "." in inner and inner.split(".")[0] in self.resources:
                            logical, attribute = inner.split(".", 1)
                            return self.attribute(logical, attribute)
                        return self.reference(inner)
                    found.append(re.sub(r"\$\{([^}]+)\}", value, str(text)))
                return list(dict.fromkeys(found))
        return [{key: self.resolve(value) if isinstance(value, (dict, list, str)) else value for key, value in node.items()}]

    def roles(self):
        return {logical: r for logical, r in self.resources.items() if r["Type"] == "AWS::IAM::Role"}


# --- IAM's evaluation ---------------------------------------------------------------------------------------------------

def pattern(text):
    """IAM's wildcards as a regular expression: * any characters, ? one; nothing else is special."""
    return re.compile("".join(".*" if c == "*" else "." if c == "?" else re.escape(c) for c in text), re.S)


def matches(value, wildcard, case=True):
    return bool(pattern(wildcard.lower() if not case else wildcard).fullmatch(value.lower() if not case else value))


def covers(wider, narrower):
    """Every string `narrower` (an IAM pattern) matches, `wider` matches too: each * of `narrower` is taken by a * of
    `wider` (a sufficient test, never a false yes)."""
    @functools.lru_cache(maxsize=None)
    def at(i, j):
        if i == len(wider):
            return j == len(narrower)
        if wider[i] == "*":
            return at(i + 1, j) or (j < len(narrower) and at(i, j + 1))
        if j == len(narrower):
            return False
        if wider[i] == "?":
            return narrower[j] != "*" and at(i + 1, j + 1)
        return wider[i] == narrower[j] and at(i + 1, j + 1)
    return at(0, 0)


def as_list(value):
    return value if isinstance(value, list) else [value]


class Statement:
    def __init__(self, doc, stack, where):
        unknown = set(doc) - {"Sid", "Effect", "Action", "Resource", "Condition"}
        if unknown:
            raise ValueError(f"{where}: {sorted(unknown)} is not evaluated here")
        self.where, self.sid, self.effect = where, doc.get("Sid"), str(doc["Effect"])
        self.actions = [str(a) for a in stack.resolve(doc["Action"])]
        self.resources = [str(r) for r in stack.resolve(doc["Resource"])]
        self.conditions = {}
        for operator, keys in (doc.get("Condition") or {}).items():
            resolved = {}
            for key, values in keys.items():
                resolved[str(key)] = [str(v) for v in stack.resolve(values)]
            self.conditions[str(operator)] = resolved

    def __repr__(self):
        return f"{self.where}:{self.sid or ''}"

    def applies(self, action, resource, context):
        return (any(matches(action, a, case=False) for a in self.actions)
                and any(matches(resource, r) for r in self.resources)
                and all(condition(op, key, values, context) for op, keys in self.conditions.items() for key, values in keys.items()))


def condition(operator, key, values, context):
    """One condition of a statement against the request's context, as IAM evaluates it (the operators the templates use)."""
    qualifier, _, op = operator.rpartition(":")
    present = key in context
    given = as_list(context.get(key, []))
    negated = "Not" in op
    base = op.replace("Not", "")
    if base in ("StringEquals", "ArnEquals"):
        test = lambda v: any(v == w for w in values)  # noqa: E731
    elif base in ("StringLike", "ArnLike"):
        test = lambda v: any(matches(v, w) for w in values)  # noqa: E731
    else:
        raise ValueError(f"operator {operator} is not evaluated here")
    if qualifier == "ForAllValues":
        result = all(test(v) for v in given)
    elif qualifier == "ForAnyValue":
        result = any(test(v) for v in given)
    elif qualifier:
        raise ValueError(f"operator {operator} is not evaluated here")
    else:
        if not present:
            return negated  # a key absent: a positive operator fails, a negated one holds
        result = any(test(v) for v in given)
    return not result if negated else result


def decision(statements, action, resource, context=None):
    """IAM's decision for one request: 'deny' (an explicit Deny applies), 'allow', or 'implicit' (nothing allows it)."""
    context = context or {}
    if any(s.effect == "Deny" and s.applies(action, resource, context) for s in statements):
        return "deny"
    if any(s.effect == "Allow" and s.applies(action, resource, context) for s in statements):
        return "allow"
    return "implicit"


def policy(document, stack, where):
    return [Statement(s, stack, f"{where}[{n}]") for n, s in enumerate(as_list(document["Statement"]))]


def role_policies(stack, logical):
    """The statements of a role's inline policies and of the managed policies of the same template it takes."""
    props = stack.resources[logical]["Properties"]
    found = []
    for inline in props.get("Policies") or []:
        found += policy(inline["PolicyDocument"], stack, f"{stack.file}:{logical}:{inline['PolicyName']}")
    for arn in props.get("ManagedPolicyArns") or []:
        if isinstance(arn, dict) and set(arn) == {"Ref"} and stack.resources.get(arn["Ref"], {}).get("Type") == "AWS::IAM::ManagedPolicy":
            managed = stack.resources[arn["Ref"]]["Properties"]["PolicyDocument"]
            found += policy(managed, stack, f"{stack.file}:{arn['Ref']}")
    return found
