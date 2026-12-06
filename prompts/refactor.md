# Refactor

<task>
Describe the code to refactor and the specific maintainability, readability, performance, or structure goal.
</task>

<context>
- Repo:
- Relevant files:
- Current pain point:
- Constraints:
</context>

<refactor_goals>
Preserve external behavior and public contracts. Improve the target area without changing business logic unless explicitly requested.
</refactor_goals>

<verification_loop>
Run the full relevant test suite for the affected area, plus any compile, lint, or type-check commands used by the project. Document skipped checks and why.
</verification_loop>

<action_safety>
Do not broaden the refactor beyond the requested scope. Do not mix behavior changes with structural changes unless required to keep tests passing.
</action_safety>

<!-- Include the standardized handoff footer from _handoff-footer.md at the end of the final response. -->
