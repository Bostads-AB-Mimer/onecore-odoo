# MIM-2346 Följare på kopierade ärenden och ärenden som hämtas hem

Goal: a copy has only the copier as follower; when an ärende moves to another resource group, contractors outside it stop following it, with a silent note.

## Plan
1. `user_id` gets `copy=False`, so a copy starts without Resurs and the copied Resurs no longer follows it.
2. `ExternalContractorService.unfollow_outside_team` / `schedule_unfollow_outside_team` unsubscribe outside contractors and log one note.
3. `write()` calls the schedule for ärenden whose `maintenance_team_id` changed (same `team_before` comparison as `pass_on`, covers the Återsänd handback); it runs at precommit.
4. After a contractor returns an ärende from the form, the form goes back to the list.
5. AGENTS.md documents the rule.

## Decisions
- "Hämta hem" = any change of resource group, including the Återsänd handback (ticket decision 2026-12-08).
- Only contractors stop following; internal followers stay (ticket decision).
- Everyone in `group_external_contractor` outside the new team is removed, also those added by hand, except the new Resurs, the Beställare and OdooBot; this clears older leftovers on the next move.
- A copy starts without Resurs in Väntar på handläggning; the copied Resurs was the only way anyone but the copier ended up following it.
- Removal runs at precommit: same transaction, after web_save's re-read, so Återsänd by a contractor doesn't raise AccessError.
- The note is logged without notifications, in hardcoded Swedish, and names no team.
- After Återsänd the contractor is sent back to the list, since nothing on the form can succeed.
- Existing outside followers are left; a one-off cleanup is a separate follow-up (a migration can't be undone).
- OneCore never changes the team of an existing ärende, so no OneCore write is affected.
