# Fix Bug

<task>
Describe the bug, including reproduction steps, expected behavior, and actual behavior.
</task>

<context>
- Repo:
- Relevant files:
- Logs or errors:
- Constraints:
</context>

<root_cause>
Identify the root cause from code evidence before changing behavior. Note the smallest code path that explains the failure.
</root_cause>

<fix_contract>
Make the minimal change that fixes the bug without changing unrelated behavior. Add or update regression tests that fail before the fix and pass after it.
</fix_contract>

<verification_loop>
Run the targeted regression test and any adjacent test suite needed to cover the affected behavior. Document skipped checks and why.
</verification_loop>

<!-- Include the standardized handoff footer from _handoff-footer.md at the end of the final response. -->
