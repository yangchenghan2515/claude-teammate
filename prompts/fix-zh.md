# 修复 Bug

<task>
描述 bug，包括复现步骤、预期行为和实际行为。
</task>

<context>
- Repo:
- Relevant files:
- Logs or errors:
- Constraints:
</context>

<root_cause>
在改变行为之前，先基于代码证据识别根因。指出能解释故障的最小代码路径。
</root_cause>

<fix_contract>
用最小改动修复 bug，不改变无关行为。添加或更新回归测试，使其在修复前失败、修复后通过。
</fix_contract>

<verification_loop>
运行目标回归测试，以及覆盖受影响行为所需的相邻测试套件。记录跳过的检查及原因。
</verification_loop>

<!-- 最终回复末尾必须包含 _handoff-footer.md 定义的标准 handoff 块。 -->
