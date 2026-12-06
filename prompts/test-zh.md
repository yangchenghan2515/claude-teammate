# 编写测试

<task>
描述需要补充测试覆盖的行为，以及添加覆盖的原因。
</task>

<context>
- Files under test:
- Test framework:
- Existing test files:
- Coverage goals:
</context>

<test_scope>
覆盖正常路径、边界条件和错误路径。优先使用现有本地测试辅助工具和 fixtures，而不是新增基础设施。
</test_scope>

<verification_loop>
先运行新增或修改的测试，再运行能证明测试已正确集成到项目中的最小范围套件。
</verification_loop>

<action_safety>
除非为了让代码可测试而必须，否则不要修改生产行为；如必须修改，也要保持最小化。
</action_safety>

<!-- 最终回复末尾必须包含 _handoff-footer.md 定义的标准 handoff 块。 -->
