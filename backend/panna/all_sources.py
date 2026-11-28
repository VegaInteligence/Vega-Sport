"""Metadata-only discovery across PannaData publication channels.

The existing Asset plan is preserved for downstream consumers. Discovery does not
fetch payloads, resolve scope by filename, or authorize writes.
"""

from collections import defaultdict
from dataclasses import dataclass
import hashlib
import json
import re
import urllib.error
from urllib.parse import quote, urljoin, urlsplit

from panna import registry
from panna.sources import Asset, SourceError, _OPENER, _request


R2_MANIFEST = 'https://data.inthegame.blog/football/bus_manifest.json'
_RELEASE_DESTINATIONS = {'github.com', 'release-assets.githubusercontent.com', 'objects.githubusercontent.com'}
_METADATA_LIMIT = 8 << 20
_PIN = re.compile(r'[0-9a-f]{64}')
_MEDIA_VARIANTS = {'headshots', 'headshots-card'}
_MEDIA_KEY = re.compile(r'[A-Za-z0-9_-]{1,100}')


class DiscoveryError(SourceError):
    """Publication metadata is not trustworthy enough to dispatch."""


def _read_metadata(url, limit, token):
    host = urlsplit(url).hostname
    allowed = _RELEASE_DESTINATIONS if host == 'github.com' else {host}
    for _ in range(6):
        current = urlsplit(url)
        if current.scheme != 'https' or current.hostname not in allowed or current.username or current.password or current.port:
            raise DiscoveryError('INVALID_METADATA_URL')
        try:
            accept = 'application/vnd.github+json' if current.hostname == 'api.github.com' else 'application/octet-stream'
            with _OPENER.open(_request(url, token, accept=accept), timeout=20) as response:
                return response.read(limit+1)
        except urllib.error.HTTPError as exc:
            if exc.code in (301,302,303,307,308) and exc.headers.get('Location'):
                url = urljoin(url, exc.headers['Location'])
                continue
            raise DiscoveryError('METADATA_UNAVAILABLE', detail=f'HTTP {exc.code}') from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise DiscoveryError('METADATA_UNAVAILABLE', detail=type(exc).__name__) from None
    raise DiscoveryError('METADATA_REDIRECT_LIMIT')


def _metadata(reader, url, limit, pin=None):
    raw = reader(url,limit)
    if not isinstance(raw, bytes):
        raise DiscoveryError('INVALID_METADATA_BODY')
    if len(raw)>limit:
        raise DiscoveryError('METADATA_SIZE_LIMIT')
    if pin and (len(raw)!=pin.bytes or hashlib.sha256(raw).hexdigest()!=pin.sha256):
        raise DiscoveryError('MANIFEST_PIN_MISMATCH', pin.name)
    try:
        return json.loads(raw)
    except (ValueError, UnicodeError) as exc:
        raise DiscoveryError('INVALID_METADATA_JSON') from exc


def _pages(reader, endpoint):
    for page in range(1,101):
        rows=_metadata(reader,f'{endpoint}?per_page=100&page={page}',_METADATA_LIMIT)
        if not isinstance(rows,list) or len(rows)>100 or any(not isinstance(r,dict) for r in rows):
            raise DiscoveryError('INVALID_LISTING_PAGE')
        yield from rows
        if len(rows)<100:
            return
    raise DiscoveryError('LISTING_PAGE_LIMIT')


def _component(value, allow_slash=False):
    if not isinstance(value,str) or not value or len(value)>512 or any(ord(c)<32 for c in value):
        raise DiscoveryError('INVALID_ASSET_NAME')
    pieces=value.split('/')
    if any(x in ('','.','..') for x in pieces) or (len(pieces)>1 and not allow_slash) or '\\' in value:
        raise DiscoveryError('INVALID_ASSET_NAME')
    return value


def _pin(digest):
    if not isinstance(digest,str):
        return ''
    digest=digest.removeprefix('sha256:')
    return digest if _PIN.fullmatch(digest) else ''


def _size(size):
    if type(size) is not int or size<0:
        raise DiscoveryError('INVALID_ASSET_SIZE')
    return size


def _release_url(repo,tag,name):
    return f'https://github.com/{repo}/releases/download/{quote(tag,safe="")}/{quote(name,safe="")}'


def _github_assets(reader, api, repo):
    releases={}
    for row in _pages(reader,f'{api}/repos/{repo}/releases'):
        if row.get('draft'):
            continue
        tag=_component(row.get('tag_name'),allow_slash=True)
        rid=row.get('id')
        if type(rid) is not int or rid<=0 or tag in releases:
            raise DiscoveryError('INVALID_RELEASE_ID',tag)
        releases[tag]=rid
    if not releases:
        raise DiscoveryError('RELEASE_MISSING')
    for tag,rid in sorted(releases.items()):
        assets={}
        for row in _pages(reader,f'{api}/repos/{repo}/releases/{rid}/assets'):
            name=_component(row.get('name'))
            url=_release_url(repo,tag,name)
            if row.get('browser_download_url')!=url:
                raise DiscoveryError('INVALID_ASSET_URL',name)
            if name in assets:
                raise DiscoveryError('DUPLICATE_ASSET',name)
            asset_id=row.get('id')
            if type(asset_id) is not int or asset_id<=0:
                raise DiscoveryError('INVALID_ASSET_ID',name)
            assets[name]=Asset('github',tag,name,_pin(row.get('digest')),
                               _size(row.get('size')),asset_id,row.get('updated_at'),url)
        yield tag,assets


def _manifest(body, tag):
    if not isinstance(body,dict) or body.get('schema_version')!=1 or body.get('tag')!=tag:
        raise DiscoveryError('INVALID_MANIFEST_CONTRACT',tag)
    generation=body.get('generation')
    seen={}
    if not isinstance(generation,str) or not generation or not isinstance(body.get('assets'),list):
        raise DiscoveryError('INVALID_MANIFEST_CONTRACT',tag)
    for row in body['assets']:
        if not isinstance(row,dict):
            raise DiscoveryError('INVALID_MANIFEST_CONTRACT',tag)
        name=_component(row.get('name'))
        if name in seen:
            raise DiscoveryError('DUPLICATE_ASSET',name)
        digest=_pin(row.get('sha256'))
        if not digest:
            raise DiscoveryError('MANIFEST_DIGEST_MISSING',name)
        seen[name]=(digest,_size(row.get('bytes')))
    return generation,seen


@dataclass(frozen=True)
class ListingAttestation:
    generation: str | None
    manifest_sha256: str | None
    claims: dict[str, tuple[str, int]]

    def status_for(self, asset: Asset) -> str:
        if asset.name=='bus_manifest.json' and self.manifest_sha256:
            return 'verified_manifest_metadata'
        claimed=self.claims.get(asset.name)
        if claimed is None:
            return 'listing_only'
        return 'manifest_attested' if claimed==(asset.sha256,asset.bytes) else 'generation_conflict'


def attest_listing(release, listing: dict[str, Asset], *, token=None, read_metadata=None) -> ListingAttestation:
    """Compare a caller's existing GitHub asset listing with its one pinned official manifest."""
    release=_component(release,allow_slash=True)
    bus=listing.get('bus_manifest.json')
    if bus is None:
        return ListingAttestation(None,None,{})
    if (bus.origin!='github' or bus.container!=release or bus.name!='bus_manifest.json'
            or bus.url!=_release_url(registry.REPO,release,bus.name)):
        raise DiscoveryError('INVALID_ASSET_URL',bus.name)
    if not _PIN.fullmatch(bus.sha256 or '') or _size(bus.bytes)>_METADATA_LIMIT:
        raise DiscoveryError('MANIFEST_PIN_MISMATCH',release)
    reader=read_metadata or (lambda url,limit:_read_metadata(url,limit,token))
    generation,claims=_manifest(_metadata(reader,bus.url,_METADATA_LIMIT,bus),release)
    return ListingAttestation(generation,bus.sha256,claims)


def _key(origin,container,name):
    return ':'.join(quote(s,safe='') for s in (origin,container,name))


def _asset_row(asset, verification, generation, params, claim=None):
    recipes, prior_recipes, handlers, missing, verified_scope=params
    key=_key(asset.origin,asset.container,asset.name)
    recipe=recipes.get(asset.sha256)
    basis='exact_pinned_digest' if recipe else None
    if not recipe and key in prior_recipes:
        recipe=prior_recipes[key]
        basis='prior_key_requires_new_schema_attestation'
    known=asset.sha256 in missing
    if verification=='generation_conflict':
        state='generation_conflict'
    elif not asset.sha256:
        state='unverified_digest'
    elif known:
        state='known_unavailable'
    elif asset.name=='bus_manifest.json':
        state='metadata_only'
    elif not recipe or recipe=='requires_explicit_scope_handler':
        state='scope_pending'
    elif recipe not in handlers:
        state='in_scope_pending_codec' if asset.sha256 in verified_scope else 'scope_classification_pending_codec'
    else:
        state='pending_handler_attestation'
    return {**asset.to_plan(),'kind':'publication','source_key':key,
            'verification':verification,'generation':generation,'scope_recipe':recipe,'scope_recipe_basis':basis,'disposition':state,
            'scope_status':'eligible_rows_attested_in_pinned_asset' if asset.sha256 in verified_scope else 'requires_classification',
            'availability':'known_unavailable' if known else 'not_probed','manifest_claim':claim,'promote':False}


def _archive_metadata(assets,receipts):
    containers={a['sha256'] for a in assets if a['sha256'] and a['name'].endswith(('.tar.gz','.zip'))}
    seen=set()
    output=[]
    for row in receipts:
        outer=_pin(row.get('container_sha256')); inner=_pin(row.get('member_sha256'))
        if outer not in containers:
            continue
        name=_component(row.get('member'),allow_slash=True)
        key=outer,name
        if key in seen:
            raise DiscoveryError('DUPLICATE_ARCHIVE_MEMBER',name)
        if not inner:
            raise DiscoveryError('MANIFEST_DIGEST_MISSING',name)
        seen.add(key)
        output.append({'container_sha256':outer,'member_sha256':inner,'member':name,
                       'scope_recipe':row.get('scope_classifier'),'disposition':'member_scope_and_codec_pending','promote':False})
    return sorted(output,key=lambda r:(r['container_sha256'],r['member']))


def _media_metadata(receipts):
    output={}
    for row in receipts:
        key=row.get('player'); variant=row.get('variant')
        digest=_pin(row.get('sha256'))
        if (not isinstance(key,str) or not _MEDIA_KEY.fullmatch(key) or variant not in _MEDIA_VARIANTS
                or row.get('status')!='verified_frozen_observation' or not digest):
            raise DiscoveryError('INVALID_MEDIA_ATTESTATION')
        ident=variant,key
        if ident in output:
            raise DiscoveryError('DUPLICATE_ASSET',key)
        output[ident]={'player':key,'variant':variant,'sha256':digest,'bytes':_size(row.get('bytes')),
         'url':f'https://data.inthegame.blog/football/{variant}/{key}.webp',
         'scope_recipe':'eligible_player_and_media_rights','disposition':'frozen_media_pending_scope_and_rights','promote':False}
    return [output[k] for k in sorted(output)]


def _supplemental_metadata(receipts):
    output={}
    for row in receipts:
        name=_component(row.get('name'),allow_slash=True)
        digest=_pin(row.get('sha256'))
        url=row.get('url')
        filename=quote(name,safe='/')
        r2_url='https://data.inthegame.blog/football/'+filename
        raw_url=rf'https://raw\.githubusercontent\.com/{re.escape(registry.REPO)}/[0-9a-f]{{40}}/{re.escape(filename)}'
        if not digest or not isinstance(url,str) or (url!=r2_url and not re.fullmatch(raw_url,url)):
            raise DiscoveryError('INVALID_SUPPLEMENTAL_ATTESTATION',name)
        key=(name,digest)
        if key in output:
            raise DiscoveryError('DUPLICATE_ASSET',name)
        output[key]={'name':name,'sha256':digest,'bytes':_size(row.get('bytes')),'url':url,
                     'disposition':'frozen_supplement_pending_republication_proof','promote':False}
    return [output[k] for k in sorted(output)]


def discover_inventory(
    *, token=None, read_metadata=None, scope_recipes=None, scope_recipes_by_source=None, supported_recipes=(),
    in_scope_sha256=(), unavailable_sha256=(), archive_receipts=(), media_receipts=(), supplemental_receipts=(),
):
    """Return source-key plans, digest aliases and metadata-only dispositions.

    read_metadata(url, limit) -> bytes can be injected for fixtures. Optional
    archive and media receipts are validated metadata already produced externally,
    never a request to fetch those contents.
    """
    reader=read_metadata or (lambda url,limit:_read_metadata(url,limit,token))
    params=(scope_recipes or {},scope_recipes_by_source or {},set(supported_recipes),
            set(unavailable_sha256),set(in_scope_sha256))
    assets=[]
    channels=[]
    for tag,listing in _github_assets(reader,registry.GITHUB_API,registry.REPO):
        attested=attest_listing(tag,listing,read_metadata=reader)
        generation,claims=attested.generation,attested.claims
        channels.append({'origin':'github','container':tag,'generation':generation,
                         'manifest_sha256':attested.manifest_sha256,
                         'listed_assets':len(listing),'manifest_claims':len(claims)})
        for name in sorted(listing):
            asset=listing[name]
            claimed=claims.get(name)
            state=attested.status_for(asset)
            claim={'sha256':claimed[0],'bytes':claimed[1]} if claimed else None
            assets.append(_asset_row(asset,state,generation,params,claim))
        for name,(digest,size) in sorted(claims.items()):
            if name in listing:
                continue
            asset=Asset('github',tag,name,digest,size,url=_release_url(registry.REPO,tag,name))
            row=_asset_row(asset,'generation_conflict',generation,params,{'sha256':digest,'bytes':size})
            row['kind']='manifest_only_claim'
            assets.append(row)
    generation,claims=_manifest(_metadata(reader,R2_MANIFEST,_METADATA_LIMIT),'inthegame-data/football')
    channels.append({'origin':'r2','container':'football','generation':generation,
                     'listed_assets':len(claims),'manifest_claims':len(claims)})
    for name,(digest,size) in sorted(claims.items()):
        url='https://data.inthegame.blog/football/'+quote(name,safe='')
        asset=Asset('r2','football',name,digest,size,url=url)
        assets.append(_asset_row(asset,'manifest_attested',generation,params,{'sha256':digest,'bytes':size}))
    aliases=defaultdict(list)
    sizes={}
    for row in assets:
        digest=row['sha256']
        if digest and row['kind']=='publication':
            if sizes.setdefault(digest,row['bytes'])!=row['bytes']:
                raise DiscoveryError('CONFLICTING_DIGEST_SIZE',digest)
            aliases[digest].append(row['source_key'])
    return {'channels':channels,'assets':assets,'digests':{d:sorted(keys) for d,keys in sorted(aliases.items())},
            'archive_members':_archive_metadata(assets,archive_receipts),'media':_media_metadata(media_receipts),
            'supplemental':_supplemental_metadata(supplemental_receipts)}
