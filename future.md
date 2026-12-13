# Future directions

## Explore mcpfs

Try mounting a generated benchmark’s MCP tools with mcpfs so a shell agent can discover and run them as commands. Compare task completion and tool-call errors with native tool calling on the same scenarios. [mcpfs repository](https://github.com/openai/mcpfs)

## Task diversity experiment

Measure how much behavior-guided planning improves diversity within a world and whether similarity filtering adds further gains. Test three arms with a target of 100 published scenarios per world and seed.

| Arm | Generation and selection |
| --- | --- |
| Baseline | Use the current planner and its existing acceptance rules. |
| Behavior-guided | Set coverage targets for how the agent finds evidence and what it must do with it. For example, evidence can come from a supplied ID or a search, and the task can require acting, asking for clarification, or escalating. Fill each target in generation order using scenarios that pass replay. |
| Behavior-guided with embedding and tool-call comparison | Use the same coverage targets. Skip a candidate if an accepted scenario with the same behavior has both high task-instruction embedding similarity and the same normalized reference tool-call signature. Build the signature from the ordered tool operations and argument roles, with concrete values like message IDs removed. |



work on addding custom task behaviour
review task.behaviours, work on gerenating differnt departments in the same world and connecting departments.
work run a lot of ablations , for example; difficulty, task.behaviours vs just using embeddings to compare similaties vs both
An expiry-date lookup and a multi-step investigation involving dependent writes receive the same difficulty.

I would initially estimate difficulty using measurable characteristics:

- Number of necessary information sources.
- Number of dependent operations.
- Search-space size.
- Number of plausible distractors.
- Conditional decisions.
- Arithmetic complexity.
- Required cross-application coordination.

Eventually, calibrate these estimates using actual solver performance.
