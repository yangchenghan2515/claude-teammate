# Write Tests

<task>
Describe the behavior that needs test coverage and the reason coverage is being added.
</task>

<context>
- Files under test:
- Test framework:
- Existing test files:
- Coverage goals:
</context>

<test_scope>
Cover the normal path, boundary conditions, and error paths. Prefer existing local test helpers and fixtures over new infrastructure.
</test_scope>

<verification_loop>
Run the new or changed tests, then run the smallest broader suite that proves the tests integrate with the project.
</verification_loop>

<action_safety>
Do not modify production behavior unless required to make code testable, and keep any such changes minimal.
</action_safety>

<!-- Include the standardized handoff footer from _handoff-footer.md at the end of the final response. -->
