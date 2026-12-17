# Command confirmations

Approvals asked for in Claude sessions, to help build permission allow-lists in Claude's settings (CLAUDE.md section 6).

- [ ] **2026-12-17 19:15**
  - **Permission Type:** Bash command (git)
  - **Action/Command Pattern:** `git add <paths>`, `git commit -m <message>`, `git push origin <branch>`
  - **Exact Action/Command Requested:** commit the dashboard widgets batch and the trade-history batch on
    `remove-old-sync`, then `git push origin remove-old-sync`

- [ ] **2026-12-17 20:45**
  - **Permission Type:** PowerShell command (system install, admin)
  - **Action/Command Pattern:** `wsl --install --no-distribution`, `winget install <package-id>`, `Restart-Computer`
  - **Exact Action/Command Requested:** install WSL2 (`wsl --install --no-distribution`) and Docker Desktop
    (`winget install -e --id Docker.DockerDesktop`) on the home laptop, then restart Windows after the full
    data sync finishes, so FINOS Workspace can run
