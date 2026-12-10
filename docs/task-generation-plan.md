# Enterprise task generation implementation plan

Implement behavior-directed task generation against a reusable company database and communication history. A saved Sales world should support a direct lookup, a calculation, and a search that requires choosing the right thread. Each attempt should start from its own saved scenario state.

## Implementation tasks

1. **Make behaviors selectable.** Package the [behavior catalog](../configs/behaviors.md) so an installed library can read it. Use its headings as stable IDs. Read the enabled behaviors from `[tasks.behaviors]` in the workflow TOML. An explicit table selects the listed entries. Omission should keep existing configs usable. Give the planner short descriptions for selection and the full guidance and examples for the selected behavior. Custom behaviors should be possible without editing an installed package. The exact customization syntax was deferred. Leave difficulty settings and difficulty allocation out of this feature.
2. **Plan around behavior coverage.** Use the world's actual tools and scoring capabilities to identify feasible targets. Give each enabled, feasible behavior a turn before repeating one, within the requested plan count. The LLM invents the business task and specifies the public clues, decision or calculation, required starting facts, and observable success condition. Keep private record IDs and answers out of search instructions. Report unsupported targets and counts of published scenarios by behavior. Begin with direct lookup, calculation, and search. Extend coverage to the other catalog entries as their data and grading requirements are supported.
3. **Generate the shared company data.** Give the LLM the company context, entity schema, configured population, available apps, and valid time window. It authors coherent business records and the configured number of company communications, including participants, thread relationships, content, and exact timestamps. With `events = 40`, generate 40 shared communications in addition to the business rows. Python assigns stable IDs, resolves references, validates data, and persists the baseline once per world. Reuse it when generating more scenarios or bundles for that world.
4. **Populate each scenario from the baseline.** Inspect existing entity rows and messages before requesting additions. Reuse suitable records by identity. Have the LLM supply missing business facts or correspondence and exact message timestamps. Python loads the resulting scenario data into the domain database and app simulators. Messages must be discoverable through the agent's allowed tools, with meaningful chronological order. A case-specific addition must be visible only in that case. Preserve the saved baseline and existing session isolation.
5. **Render, grade, and publish.** Turn the draft request into a concrete instruction using public clues from the finished state. Determine the correct outcome from the entire populated state, including background records. Replay through the public tools, check plausible wrong outcomes, and publish only validated cases. Preserve supported CLI and SDK workflows for existing configs and bundles. Update the relevant workflow examples and documentation.

## Generation flow

Workflow TOML and packaged catalog → generate and validate company, schema, apps, and tools → select feasible behaviors → LLM proposes task plans → validate plans → create or load the world's saved business records and communication history → reuse evidence and populate each variant → render its public request and private verifier → replay and publish → open an isolated session per attempt.

## End-to-end acceptance

Use one Sales world with 40 communications. The following names and values illustrate the relationships. Live generation can produce equivalent cases.

- **Direct lookup.** Fetch a field from an identified opportunity. Demonstrate reuse of an existing business row with zero additional messages.
- **Calculation.** An opportunity for 25 seats at an approved annual price of $120 per seat supports a $3,000 annual quote. Check the result through an agent-visible, gradable response. An incorrect value must fail.
- **Search.** The baseline contains Mara's Monday Berlin request and Thursday Paris request. One scenario adds a Wednesday Berlin revision at its LLM-specified time. The public request identifies Mara and Berlin. Replying to Wednesday's thread passes. Replying to the newer Paris thread or the older Berlin thread fails. Check the actual messages, timestamps, and tool results. Keep the right thread ID private.
- **Reuse and isolation.** Confirm that the baseline survives generating another case or bundle from the same world. The example lookup retains 40 communications and the example search has 41. Mutate the search session, reopen it, and verify the published starting state is restored and sibling scenarios are unaffected.
- **Evidence.** Run relevant tests through `uv run`. Exercise the normal generation, bundle validation, replay, and evaluation entry points using a fresh output path. Use the configured generation endpoint for a real run when available. Distinguish live generation from fixture-backed checks, record the commands and results, and identify actual external blockers. See the [workflow commands](workflows.md).

## Coordination

Set a goal in the implementation chat to deliver and verify this flow. Use sub-agents for bounded work on planning, population, and verification. Agree on the shared data contracts before parallel edits. The lead owns integration, the end-to-end run, and the final evidence. Follow [AGENTS.md](../AGENTS.md), inspect the current worktree, and preserve unrelated user edits and existing generated outputs.
