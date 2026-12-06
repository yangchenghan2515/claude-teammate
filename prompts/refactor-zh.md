# 重构

<task>
描述要重构的代码，以及具体的可维护性、可读性、性能或结构目标。
</task>

<context>
- Repo:
- Relevant files:
- Current pain point:
- Constraints:
</context>

<refactor_goals>
保持外部行为和公共契约不变。除非明确要求，否则不要改变业务逻辑，只改进目标区域。
</refactor_goals>

<verification_loop>
运行受影响区域的完整相关测试套件，以及项目使用的编译、lint 或类型检查命令。记录跳过的检查及原因。
</verification_loop>

<action_safety>
不要把重构范围扩大到请求之外。除非为了让测试通过而必须，否则不要把行为变更和结构变更混在一起。
</action_safety>

<!-- 最终回复末尾必须包含 _handoff-footer.md 定义的标准 handoff 块。 -->
