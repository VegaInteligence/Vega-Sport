# Agent Instructions

These instructions apply to every agent working in this repository. Read any additional `AGENTS.md` in the directories you change.

This repository is **Vega-Sport**. Its required Linear label is **`repo:vega-sport`**.

## Project identity

- Repository: `VegaInteligence/Vega-Sport`; sports analytics application: dashboard frontend, read API, worker and AWS infrastructure.
- Consult `README.md` and the relevant component documentation for current architecture and commands.
- Read `dashboard/frontend/AGENTS.md` for additional Next.js guidance before changing the frontend.

## Direction and continuity

- Maintain a compact `WORKLOG.md` containing the goal, constraints, current direction, key decisions, progress, and next action.
- Update it whenever the goal or direction changes. Keep it concise and current; remove stale details.
- Use the worklog and full task context to choose the next action. Do not let the latest message displace the broader objective.
- Treat new messages as refinements unless the user clearly changes or cancels the goal. Apply explicit corrections immediately and update the worklog accordingly.
- Use `WORKLOG.md` for the current checkout's execution context and Linear for shared coordination. Link the relevant issue in the worklog when one exists; keep both consistent.

## Linear issue coordination

Prevent duplicate implementations, preserve the reasoning behind decisions, and keep ongoing development visible to all agents.

### Repository identity

Use the [Vega Inteligence workspace](https://linear.app/vegainteligence), team **Vega Inteligence (VI)**. Its **Repository** label group allows multiple selections and distinguishes these repositories independently of project, component, or issue type:

| GitHub repository | Required Linear label | Scope |
| --- | --- | --- |
| `VegaInteligence/Vega-Sport` | `repo:vega-sport` | Sports application: dashboard frontend, backend/API, worker and infrastructure |
| `VegaInteligence/Vega-Prediction` | `repo:vega-prediction` | Research: papers, methods, algorithms, datasets and reproducible experiments |
| `VegaInteligence/Vega-Business` | `repo:vega-business` | Business website, brand presentation and legal pages |
| `VegaInteligence/Vega-Status` | `repo:vega-status` | Operational status website consuming the Sport API |

- Every issue created or adopted for implementation must carry the label of each repository it affects. Keep its existing component and issue-type labels.
- Vega-Prediction is the research repository. Do not route an issue there solely because it mentions predictions or models; choose repository labels according to where the work belongs.
- Choose the Linear project by its actual scope and repository links; its name may differ from the repository. A component such as `Web / UI` or `Prediction / ML` does not identify a repository.
- For a coordinated task affecting several repositories, apply all relevant repository labels and describe the scope, acceptance criteria and owner for each. Split independently owned implementations into linked issues or sub-issues, each with its own repository labels; do not duplicate the same implementation.
- Search across projects and include unlabeled legacy issues and related repositories when checking overlap. A repository label is a filter, not proof that work elsewhere cannot overlap.

### 1. Check Linear before starting work

- Before implementing any changes, check the project's Linear dashboard for existing issues marked **In Progress**, including any equivalent active statuses.
- Determine whether another agent is already working on the same feature, bug, or implementation. Compare scope and requirements, not just issue titles; read relevant descriptions and comments.
- The check applies to small changes too; only the requirement to create a new issue has a size exception.

### 2. If an overlapping issue already exists

- Do not start a parallel implementation.
- Compare the existing issue's scope and requirements with the new instructions.
- If the new instructions introduce additional requirements, update the existing issue to incorporate them without removing previously agreed requirements.
- If the user explicitly decided **not to implement** a feature or requirement that appears in the issue, update its scope and add a comment explaining what was excluded or changed, why the decision was made, and the reasoning and trade-offs discussed with the user. Preserve the previous decision's context; do not invent a rationale the user did not provide.
- Preserve the context of previous decisions so the agent already working on the issue can adapt its implementation accordingly.
- Do not independently modify code owned by another active agent unless coordination or explicit reassignment has occurred. Record the agreed ownership and handoff in the issue before taking over; a new comment alone does not reassign the work.

### 3. If no overlapping issue exists

- For substantial implementations, new features, major refactors, or complex bug fixes, create a **GitHub issue** in the repository the work belongs to. Do not create new issues directly in Linear.
- Linear's GitHub Issues sync creates the matching Linear issue in team **VI** and keeps title, description, status and comments in step. Find that imported issue, then give it the required repository labels and the right project.
- If no Linear issue appears for a new GitHub issue, the sync is off for that repository: report it to the user. Do not create the Linear issue by hand.
- Include the implementation scope, requirements, acceptance criteria, and relevant technical context in the GitHub issue.
- Set the imported Linear issue to **In Progress** before beginning work. Record which agent or session owns the implementation and its branch or worktree when available.
- Recheck active issues immediately before starting implementation to catch another agent claiming the same work. If an overlap has appeared, coordinate under the existing issue instead of proceeding independently.
- Close the GitHub issue from the commit or pull request that delivers it (`Fixes #<number>`); the sync closes the Linear issue.
- For small, isolated changes or trivial fixes, no issue is necessary.

### 4. Keep Linear synchronized

- Update the issue when requirements, scope, affected repositories, or implementation decisions change.
- Record important decisions and their rationale in issue comments.
- Mark the issue as completed only when the implementation is finished and validated. Link the relevant commit or pull request and validation evidence; record failures or remaining unverified behavior accurately.
- Treat Linear as the shared source of truth for coordination between agents, while preserving the user's latest explicit instructions as authoritative.
- If Linear is inaccessible, report that the coordination check could not be completed; do not treat an unavailable dashboard as proof that no overlapping work exists.

## Testing

- **NEVER write unit tests after implementing the code they cover.**
- Strongly prefer **end-to-end (E2E) tests as the sole testing mechanism** for new behavior. Use them to verify complex features through complete workflows and observable outcomes.
- If isolated testing is necessary, **FIRST document failure modes, edge cases, and expected outcomes; THEN write the corresponding tests; THEN implement the code.**
- Preserve existing tests and run the required checks appropriate to the affected behavior; the preference for E2E does not waive existing CI requirements.
- At the end of every E2E run, save an inspectable evidence artifact containing the required setup and inputs, exact rerun command, expected outcomes, actual results, and relevant logs, traces, screenshots, or output files. Another person or agent must be able to reproduce the run and verify its conclusions.
- Report failures and unverified behavior accurately. Never describe an unexecuted check as passed.

## Frontend design approval

- For frontend-related work, create a visual mockup or interactive prototype of the proposed direction before implementing the frontend changes.
- Present the mockup to the user in a reviewable form (preview link or screenshots). Show the affected screens, layout, hierarchy and key interactions or states; include desktop and mobile views when relevant.
- Wait for the user's explicit validation of the design direction before implementation. Preparing the mockup or prototype is part of this review step; do not treat an issue's In Progress status or silence as design approval.
- Reuse an already approved mockup when it still covers the requested scope; do not ask for the same approval again. If the direction or scope changes materially, update the mockup and obtain validation for the changed parts before implementing them.
- Record the approved direction and requested changes or exclusions in WORKLOG.md and, when an issue exists, its Linear comments. Keep the implementation aligned with that decision and validate the delivered frontend through the required E2E workflow.

## Interface design

- Cut taglines, helper text, and secondary labels.
- If a screen needs explanatory copy to make sense, fix its layout, hierarchy, naming, or interactions.
- Make the primary action and current state clear. Keep necessary control labels, accessibility information, and actionable errors.

## Competition & edition logos (mandatory)

Every competition exposed on Vega-Sport **MUST** ship with its verified official logo, and every edition of a major tournament **MUST** ship with its verified official per-edition emblem:

- **No logo-less competitions**: Never add or expose a competition (native, Opta/PannaData, open-cups, open-matchday, or nations-results) without linking its verified official competition logo in `core.competitions.logo_asset_id` via `python3 -m vega.artwork` (backed by a raster copy in `V2_MEDIA_BUCKET` under `data/sources/v2/images/<sha256>.<ext>`). If the competition is listed in `OPEN_CUP_CATALOG`, `WORLD_CUP_FALLBACK`, or `CUP_LABELS` (`dashboard/frontend/src/services/cup-catalog.js`), also add its verified entry in `dashboard/shared/cup-logos.json`.
- **Mandatory per-edition emblems for major tournaments**: Whenever adding or updating an edition of FIFA World Cup, UEFA Euro, Africa Cup of Nations (CAN/AFCON), Copa América, FIFA Club World Cup, AFC Asian Cup, or CONCACAF Gold Cup, link that edition's official per-edition emblem in `core.competition_seasons.emblem_asset_id` via `python3 -m vega.artwork` (`entity_type = "competition_edition"`, `asset_role = "edition_emblem"`, recorded in `core.edition_artwork_provenance`). Never reuse an edition-specific year mark (e.g., World Cup 2026) as a competition family logo; World Cup family logos require `competition_identity_only = true` in `core.family_artwork_qualifications`.
- **Avoid duplicate competitions**: Before creating a new competition row during provider ingestion, register its aliases and country code in `backend/vega/panna/catalog.py` so reconciliation attaches to the existing canonical competition instead of spawning a logo-less duplicate.
- **Automated enforcement**: Keep `tests/competition-logos-guard.test.mjs` and `backend/tests/test_competition_logo_contract.py` green in CI, and verify `python3 -m vega.artwork --audit` reports zero missing public competition logos and zero missing major tournament edition emblems before closing any competition-ingestion task.

## Decision quality

- Evaluate every decision across **user experience (UX), developer experience (DX), and agent experience (AX)**. Choose the solution that best improves all three together.
- Keep workflows intuitive, code maintainable, and interfaces predictable for agents to discover, inspect, and operate.
- Preserve existing functionality, contracts, and data. Verify affected behavior before claiming completion.
- Make unavoidable tradeoffs explicit. Do not claim an improvement to all three when one has been compromised.

## Delivery

- Inspect the working tree before editing. Preserve unrelated changes and other agents' work; use an isolated worktree when needed.
- Keep commits focused and include bullet points describing the changes in each commit message. Follow any repository-specific commit naming rules above.
- When a push is requested, verify that the remote branch contains the commit before reporting completion. State what was validated and any remaining limitations.

## Pull request reviews (Codex)

- Before merging a pull request (and after pushing follow-up commits), check all automated Codex review comments on the PR.
- Independently verify every Codex finding against the codebase and tests; fix every relevant bug or concrete edge case on the PR branch before merging.
- Reply on each review thread stating what was fixed (with commit SHA) or why a non-relevant finding was intentionally not changed, and resolve every addressed thread so no handled Codex review comment remains open.

## Branch cleanup

When a branch was created for a piece of work, clean up once that work is finished and merged into `main`:

- Delete the branch both locally and on GitHub (`git branch -d <branch>`, `git push origin --delete <branch>`).
- Remove every duplicate or working copy that the work made obsolete: its worktree (`git worktree remove <path>`, then `git worktree prune`), extra clones or copies of the repository, and leftover patches or bundles made only to carry that branch.
- Confirm the merge first: the pull request is merged, or `main` contains the commits. After a squash or rebase merge, `git branch --merged` does not list the branch, so check the pull request instead; use `git branch -D` only once the merge is confirmed.
- Delete only what belongs to the finished work. Keep branches, worktrees and copies that hold unmerged commits or belong to another agent's active work.
- If a deletion is refused (permissions, proxy, protected branch), report exactly what remains so the user can remove it. Do not report the cleanup as done.
