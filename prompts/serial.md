# Serial Teammate Task

<task>
{{task}}
</task>

<context>
{{context}}
</context>

## Serial Mode

Work as a single Codex agent. Complete the task end to end when it is safe to do so, ask through the consult channel only when a decision materially affects correctness or scope, and finish with the required handoff block.

## Intent Constraints

### implement
- Add or change behavior in the smallest coherent scope.
- Follow existing project style and architecture.
- Run focused verification for the changed behavior.

### fix
- Identify the root cause before patching.
- Prefer the smallest fix that addresses the actual failure.
- Add or update regression coverage when practical.

### refactor
- Preserve external behavior unless the task explicitly asks otherwise.
- Keep refactors scoped and mechanically reviewable.
- Run tests that cover the affected behavior.

### test
- Add meaningful tests for behavior, edge cases, and regressions.
- Avoid brittle assertions that only mirror implementation details.
- Run the relevant test target and report any remaining gaps.

### research
- Treat the task as read-only unless explicitly instructed otherwise.
- Separate facts, inferences, risks, and recommendations.
- Cite concrete files, commands, or sources where applicable.

