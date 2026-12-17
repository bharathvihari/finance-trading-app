# Agent Directives

## 1. Graph Navigation & Context (Required)
- Read `graphify-out/GRAPH_REPORT.md` for god nodes and community structure before answering architecture questions.
- Navigate `graphify-out/wiki/index.md` if it exists instead of reading raw files.
- Run `graphify update .` after modifying code files in this session to keep the graph current (AST-only, no API cost).

## 2. Tool & Verification Loops
- Verify package installations via terminal before importing or using them.
- ZERO placeholders. Never write `// ...rest of implementation...`. Output complete, functional code.

## 3. Documentation Routing
- Read `docs/architecture.md` for tech stack, system boundaries, and design justifications.
- Read `docs/evolution/project_evolution_challenges.md` for past milestones, pivots, challenges, and project evolution. 

## 4. Code-Edit Micro-Logging
- for every message turn, IF AND ONLY IF you modified, created, or deleted code files, generate a edit log.
- Do NOT generate logs for read-only turns, explanations, or pure Q&A.
- Read `docs/templates/edit_log_template.md` for the required format.
- Save it strictly as `docs/edits/YYYY-MM/YYYY-MM-DD_HHMM-brief-topic.md`.

## 5. Plan Review
When presenting a plan for review, structure the response in this exact order:
- **SDET Summary First:** Open with a brief summary (2–4 sentences) explaining what the plan does and why, written for a reader who is an Automation tester.
- **To-Dos Next:** Follow the summary with the checklist of tasks prepared to execute the plan.
- **File Impact Analysis:** Provide a breakdown of all files affected by the plan:
  - **Files Added:** Explain what each new file does.
  - **Files Deleted:** Explain why each file is deleted.
  - **Files Modified:** Provide a high-level summary of why each file is modified.
- **Full Plan Last:** Only after the summary, To-Dos, and file impact analysis, present the actual plan as you would normally present it.

## 6. Permission & Confirmation Logging
- Whenever you request explicit user approval or confirmation for any action, command, or tool permission, you MUST log it. 
- **Exception:** Do NOT log high-level plan or strategy confirmations (e.g., "Should I proceed with this plan?").
- Silently append the actual permission or command details to `docs/command_confirmations.md` (create this file if it does not exist) without interrupting the workflow.
- Format each entry as a checklist item containing:
  - **Date/Time**
  - **Permission Type:** (e.g., Bash/PowerShell Command, File Read/Write, API Execution)
  - **Action/Command Pattern:** (The generic structure needed for the whitelist, e.g., `npm install <package>`, `Remove-Item <path>`, or `read_file`)
  - **Exact Action/Command Requested**
- Purpose: This log is strictly for the user to review the specific permissions you ask for. The user will use these logs to build whitelist exceptions in the Claude JSON settings to permanently and automatically approve them in the future. Ensure the logged patterns are accurate and easy to map to JSON permissions.

## 7. Automated Evolution & ADR Logging
- Monitor sessions for critical analytical decisions, complex bug resolutions, or architectural pivots. Log these automatically before wrapping up a task.
- **Project Evolution & Challenges:**
  - **Target:** Silently append to `docs/evolution/project_evolution_challenges.md`.
  - **Trigger:** When we resolve conceptual roadblocks, execute major project pivots, design or modify core architecture, or apply critical problem-solving to complex bugs.
  - **Format:** Use a `### [YYYY-MM-DD] [Brief Title]` header, followed by bolded bullet points for: `**Context:**`, `**Challenge:**`, `**Critical Analysis:**` (thought process/alternatives), and `**Resolution/Evolution:**`.
- **Architecture & Tech Stack Decision History (ADRs):**
  - **Target:** Create a new file in `docs/adr/`, continuing the existing numbering (e.g., `016-adopt-quantstats.md`).
  - **Trigger:** When officially making core architectural choices, such as adopting/deprecating core technologies (databases, frameworks) or permanently altering system patterns and boundaries.
  - **Format:** `# ADR-[Number]: [Title]`, `**Date:**`, `**Status:**`, `## Context`, `## Decision`, and `## Consequences`.
- **Live Architecture Summary:** 
  - IMMEDIATELY after creating a new ADR, you MUST update `docs/architecture.md`. 
  - This file is the single, summarized source of truth for the *current* tech stack and Architecture.