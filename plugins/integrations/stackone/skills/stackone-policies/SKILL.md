---
name: stackone-policies
description: Load whenever a request touches what an AI client, agent or person may do through StackOne, such as requests to block, stop, cut off, restrict or limit access or actions; only let a client or person do one job; require human approval before a call runs; watch or monitor a client; mask, hide or redact fields, pay or personal data; review, audit or explain policies; enforce, disable or delete one. Writes, tests and enforces Cedar runtime policies. Not for linking accounts.
---

# Runtime policies

**If this session lacks a policy tool the request needs, stop.** Reading or changing the project's policies needs `stackone_get_policies`; a change also needs its own tool, such as `stackone_create_policy` or `stackone_set_policy_enforcement_level` (with a `<policy_form>` block, `stackone_propose_policy` instead). If only `stackone_delete_policy` is missing, follow the delete rule below. Otherwise tell the user to do it on the Policies page in StackOne (https://app.stackone.com/settings/policies). Do not attempt the steps below or look for another route, such as `stackone_execute_action`, and never say a policy was saved, changed or enforced when no tool call did it. A general question about what policies can do needs no tool: answer it from this skill.

**Confirm before every change.** Get the user's explicit yes in chat before any call that creates, updates, assigns, enforces, disables or deletes a policy. Not every host shows an approval card, so never count on one, and the original request is not the yes. First show the policy (its name and what it stops), its scope (who and what it covers) and its enforcement level, now and after the change. Then ask, end the turn, and call only after the user agrees. A yes covers only the change you showed: if the rule, scope or level changes, ask again. Reading and testing (`stackone_get_policies`, `stackone_evaluate_policy`) need no yes.

**Questions.** Ask for a missing id or a choice the user has not made in one message, together with the confirmation when you can. Never skip a warning this skill requires.

**End level** is what the user wants to happen now. Calls refused from today: `enforced`. Watch first: `monitored`, and the summary says when and how to switch, for example by asking the agent to enforce it, which calls `stackone_set_policy_enforcement_level`. Unclear: ask; it is an unmade choice.

Steps 1 to 8 write a policy. Also: review, audit or explain (Review); turn off or pause (`stackone_set_policy_enforcement_level`, after the user's yes); delete (`stackone_delete_policy`, only on an explicit ask and after the user's yes; when you lack that tool or it is refused, tell the user to delete the policy from the Policies page, and offer `disabled` meanwhile).

Policy tools need a project admin; if refused, say so.

**StackOne dashboard only: the `<policy_form>` block.** Only StackOne's own dashboard adds this block to a message. In any other host, skip this part. The block means the admin is on the Policies page, whatever its `builder` says (with `builder="none"`, your proposal opens the builder). The rule goes into the builder for them to review, so nothing is saved from here, and their review and save there is the yes. Without the block, save as the steps say. Steps 1 to 4 apply as usual. Then:
- **Propose.** Call `stackone_propose_policy`.
- **Test.** Use `stackone_evaluate_policy` as in step 6. Fix a miss by proposing again.
- **Save nothing.** Do not call a tool that saves or changes a stored policy (create, update, replace assignments, set enforcement level, delete). The proposal replaces step 7's enforce call and the end level, and step 8's summary says what was proposed instead of what was saved. Tell the admin to review each statement in the builder and save there. To delete a policy, tell the admin to delete it from the Policies page list.
- **Propose again.** Compare your last proposal with the block's Cedar. A statement still there, edited or not, was taken. One that is gone was rejected or removed. Keep the taken statements in the new proposal.

**Suggested rules for a connector.** Read its actions with `stackone_get_connector_profiles`, then write one new policy of `forbid` statements, one per concern (compensation or offer amounts, personal data, destructive deletes, `execute` actions that skip a human step or cannot be undone), and follow steps 1 to 8, ending at the level the user wants. Put a `// Risk: <what it protects against>` comment above each statement. Where a tool writes personal data about people, add a `writeField` rule on `StackOne::Label::"personal"` with `context.tool == StackOne::Tool::"<id>"`. A `writeField` path rule uses only paths from that tool's inputs (`stackone_get_connector_profiles`); a `readField` path comes only from a logged call or a label (see Fields). With no known path, write no path rule for the tool.

**Turning an action back on.** Before calling `stackone_update_connector_profile` to enable an action, stop and tell the user this reopens it for every agent and integration using that profile. Call only after they confirm.

## Steps

**1. Read.** `stackone_get_policies`. If one already does it, say so and stop. If one covers the same rule with a different scope, amend it: it is already deciding real calls, so keep its name and every statement, exemption, comment and format you were not asked to change. Step 5 then calls `stackone_update_policy` instead of create, and a change of who it covers goes through `stackone_replace_policy_assignments`. If the rule differs, create a new policy.

**2. Find the actions.** The only tool that lists a connector's actions is `stackone_get_connector_profiles`.
- It gives the profiles; use the active, default one.
- It returns that profile's actions with id, label and effects; reads are `read` and `search`. The counts and `enabled_action_ids` always cover all.
- No profile for the connector: a connector-wide rule (`context.account in StackOne::Connector::"<key>"`) still works. A rule built from effects needs one: offer to set it up with `stackone_plan_connector_profile`.

Also collect account ids (`stackone_get_accounts`) and, for a field rule, labels or paths (see Fields).

**3. Decide what the rule covers.**

- **Block a kind of change** ("no deletes", "stop changing pay"): refuse every returned action that can produce the outcome. Also refuse each with empty effects unless its label shows a read, and name it. Do not list the actions you keep.
- **Watch a kind of change** ("monitor what it writes"): the same, scoped to the effect named. Reads stay out unless asked for.
- **Limit someone to one job** ("only let X handle recruiting"): check every action against the job. Keep every write the job does, and every read its own work needs, including reads of the records it touches and the lookups its writes depend on. When unsure about a read, keep it and say so.
- **Every route.** Cover every action that can produce the outcome (create, update, bulk, upsert, generic or raw request) in one save.
- **Count check.** For a job limit, keep plus refuse equals `actions_count`. For a block, refused plus the returned actions you left out equals the number returned.

**4. Pick the rule shape.** First one that fits. Name tools by exact id, never a glob.

| Intent | Shape |
|---|---|
| limit to a job on one connector | forbid the connector, `unless` the keep list (also refuses actions added later) |
| block or watch every `read`, `write`, `delete`, `search` or `execute` | forbid `resource in StackOne::Effect::"<effect>"`, scoped by connector if asked (covers actions added later, and every action with no declared effects, which an effect rule treats as having all of them) |
| block or watch one outcome (pay changes, offers) | forbid the refuse list (actions added later are not covered: say so) |
| ask a human to approve a call before it runs | forbid on `invokeWithoutApproval` (see Approval) |
| a whole connector | forbid `context.account in StackOne::Connector::"<key>"` |
| a whole kind of software | `resource in StackOne::Category::"<id>"` |
| a kind of field on any connector | label rule on `writeField` or `readField` |
| one field | path glob or pattern on `writeField` or `readField` |
| a value in the call | `context.args` condition (see Values) |

```cedar
// limit to a job: keep list
forbid (principal, action == StackOne::Action::"invokeTool", resource)
when { context.account in StackOne::Connector::"<key>" }
unless { resource in [StackOne::Tool::"<keep 1>", StackOne::Tool::"<keep 2>"] };

// block a kind of change: refuse list
forbid (principal, action == StackOne::Action::"invokeTool", resource)
when { resource in [StackOne::Tool::"<refuse 1>", StackOne::Tool::"<refuse 2>"] };

// every delete on one connector
forbid (principal, action == StackOne::Action::"invokeTool", resource)
when { context.account in StackOne::Connector::"<key>" && resource in StackOne::Effect::"delete" };

// pay written by any tool
forbid (principal, action == StackOne::Action::"writeField", resource)
when { resource in StackOne::Label::"compensation" };
```

**5. One message, a yes, then save.** Test before you ask: an amendment from step 1 always (its edited text, step 6), a new policy optionally. Then, in one message: the policy's name; what the rule stops and for whom, plainly; the refuse list by id (for a job limit, the keep list: every id under 40, otherwise grouped with counts, naming each judgement call); the scope sentence; the level it is saved at and the end level. Save a new policy as `monitored`, even when the end level is `enforced`: only step 7 enforces it. Ask the user to confirm and end the turn. After their yes, a new policy: `stackone_create_policy`; an amendment: `stackone_update_policy`, plus `stackone_replace_policy_assignments` if who it covers changes. Never create a second policy for an amendment.

**6. Test the policy.** `stackone_evaluate_policy` judges the rule as if enforced. Modes:
- A saved policy.
- An edit before it goes live. Do this before `stackone_update_policy`, including for a fix in step 7.
- A new rule, run before step 5's create call (it needs no saved policy). Optional: otherwise save in step 5 and test the saved policy.

One call:
- One refused action per route, expecting `deny`. At least two kept actions, expecting `allow`, one of them a read you kept as a judgement call.
- Client rule: another client expecting `allow`. Rule for everyone: no client, expecting `deny`.
- Value rule: a breaking value in every form you wrote (`"1"`, `1`, the name), and one passing value.
- Field rule: expect `mask` for a read, `deny` for a write.

**7. Fix or enforce.** A preview of a new rule missed: correct the text and preview again before creating. A saved test missed: evaluate the corrected text, show what changed and get the user's yes, then `stackone_update_policy`, then retest the saved policy. All tests met, the end level is `enforced` and the policy is not enforced yet: show the policy, its scope, the test verdicts and the move to `enforced`, and call `stackone_set_policy_enforcement_level` only after the user's yes. Ending `monitored`: leave it.

**8. Summary.** Name, level, who it covers, lists or counts, test verdicts, the scope sentence.

## Review

`stackone_get_policies`; per policy, what it stops, for whom, level. Flag `monitored` or `disabled` rules the user may think block, `permit` used to restrict, globs on tool ids, labels matched with `==`, a client test on a rule for everyone, `context.args` unguarded or on one form only, and rules aimed at project API keys or connect sessions. Change nothing unless asked.

## Reference

**Scope sentence, in every summary after saving.** "This policy applies only to calls from people signed in through an AI client, such as Claude or ChatGPT, the dashboard playground, or their own personal API key. It does not apply to calls made with a project API key or through your customers' connect sessions, and no policy can restrict those."

**Clients.** Ids as of December 2026: `claude`, `claude-code`, `chatgpt`, `codex`, `cursor`, `vscode`, `windsurf`, `gemini`, `antigravity`, `raycast`, `zed`, `other`; a client not listed is `other`. No tool returns this list, so it can go stale. Playground, personal-key and older calls carry no client, so a rule for everyone never tests the client. To single out one client: `context has client && context.client == StackOne::Client::"chatgpt"`, only on a `forbid`. Verified web clients, known by where they redirect, are currently Claude, ChatGPT and Gemini; this can change. Say a rule on any other client can be got round.

**Who it covers.** Do not write a rule aimed at a project API key or a customer's connect session: it saves but never fires. Say no policy can restrict those. Ids from `stackone_search_policy_principals` or the `User:` line, never a name; if several match, list each with its subtitle (email or member count) and ask which. "Only Jessica may" = everyone, with `unless { principal == StackOne::User::"<id>" }`. To exempt a group from a `forbid`, add `unless { principal in StackOne::Group::"<id>" }`.

**Values (`context.args`, on `invokeTool`, `invokeWithoutApproval` and `writeField` only).**
- Two guards each: `context.args.hasTag("p") && context.args.getTag("p") has str && context.args.getTag("p").str == "1"`.
- Tags: `str`, `num` (whole numbers), `dec` (every number), `bool`, and on a list path `set`, `min`, `max`.
- A string carries only `str`. Read the input's accepted forms (type, allowed values, ids) from `stackone_get_connector_profiles`, and cover each, one statement each. When it does not settle the type, write one statement per type (`str == "1"` and `num == 1`) and test both.
- Amounts, guarded like every argument check: `context.args.hasTag("p") && context.args.getTag("p") has dec && context.args.getTag("p").dec.greaterThan(decimal("1000.0"))`, never `num` (`num` is absent for non-whole values such as 1000.5, so the rule would not fire). `decimal` needs the point, even on a whole number.
- Argument paths are written as in Fields below: `compensation.amount`, `line_items[].sku`, `["first name"]`. A nested value has no tag under its bare key (`amount`). `has string` and `has text` are never true: test `str`.
- On a list path, `set` is every string element (`.set.contains("laptop")`) and `max` the highest number (`.max.greaterThan(decimal("500.0"))`), so one matching element anywhere triggers the rule.
- For a value limit on `writeField`, compare `context.args.getTag(resource.path)`, guarded with `hasTag` and `has dec`: for example a `compensation` label rule refusing over `decimal("150000.0")`.
- `&&` only. Either of two values = two `forbid` statements.

**Fields.** `readField` masks part of a response; `writeField` refuses a write.
- Label first: it covers the field on every connector, whatever its name. Only names from `stackone_get_policy_labels` (built in: `personal`, `compensation`), with `in`; refused or empty means labels are off. Project labels are admin-written: tell the user a project label's coverage has not been checked.
- A project label can carry `context`, which `stackone_get_policy_labels` returns when set: `record` lets the classifier see the record the field sits in, `input` the call's inputs, so a field named `notes` can still get the label. A rule still names only the label, with `in`, never the record or an input; no tool here changes a label's context.
- Path rules only when no label fits: they match names, so `"*salary*"` misses `base_pay` and `compensation.amount`. A glob before a pattern.
- Glob: `resource.path like "*salary*"` (whole path, case-sensitive, `*` only).
- Pattern: `resource in StackOne::Pattern::"^data\\.data\\[\\]\\.salary$"`, with `in`. It searches, so anchor with `^` and `$`. RE2, backslashes doubled.
- Response paths (`data.data[].email`) only from a logged run (`stackone_get_action_logs`), or use a label; never guess a response path or derive it from input names, the tool's name or the provider's docs. With neither, ask for a logged call of that tool.
- Written paths start at the input's name (`compensation.amount`), from `stackone_get_connector_profiles`; only `in: body` inputs are written paths, the others reach a rule as `context.args`.
- One tool only: `context.tool == StackOne::Tool::"<id>"`.
- Personal data: `readPii` on `StackOne::PiiClass::"email"` or `resource in StackOne::PiiGroup::"Contact"` (Contact, Name, Location, GovernmentId, Financial, Network, Health, Demographic), scoped with `context.account`, never `resource in Category`. To leave one class out of a group rule, add `&& resource != StackOne::PiiClass::"<class>"`. Offer `readPii` only when the user asks for redaction. When the save refuses it or warns that PII redaction is off, tell the user and leave it out: it would redact nothing.

**Categories.** `resource in StackOne::Category::"hris"` on `invokeTool`, `invokeWithoutApproval`, `readField`, `writeField`. Ids are each connector's `categories` from `stackone_get_connectors`; use none that you have not seen there. An action can be in several categories, so `unless { resource in StackOne::Category::"x" }` also exempts every action in x and another category; check before excluding one.

**Effects.** `read`, `write`, `delete`, `search`, `execute`: `resource in StackOne::Effect::"delete"` on `invokeTool` or `invokeWithoutApproval`; on `readField`, `writeField` or `readPii`, `context.tool in StackOne::Effect::"write"`. An action carries the effects its connector declares (`stackone_get_connector_profiles`); one with none declared is matched by every effect rule, so a `delete` rule also refuses it. Say so when the user asked for deletes only. If a save refuses `StackOne::Effect`, use the refuse list.

**Approval.** A `forbid` on `StackOne::Action::"invokeWithoutApproval"` pauses a matching call until a person approves it; it refuses nothing. It takes the same conditions as `invokeTool` (tool list, effect, `context.args`).
- One such statement per policy; a second need goes in a second policy.
- It pauses only at `enforced`. At `monitored` it records what it would have paused and the call runs.
- Who approves: with no approvers named, the person making the call approves their own request: say so, since that is no second pair of eyes. If the save says required approvers are not enabled, tell the user.
- Test with `stackone_evaluate_policy`: a call that would pause counts as `deny`; also test one call the rule must not pause, expecting `allow`.
- When `stackone_review_tool_approval` is not among your tools, approvals are off for the project: the rule saves and pauses nothing. Tell the user.

**Dated window.** `context.now` is unix seconds, compared with a literal: `when { context.now < 1798761600 && ... }`.

**Cannot be written; say so and offer the nearest rule.** Recurring hours or weekdays (a dated window is never swapped in silently). Prompt injection scanning (Defender setting).

**Every save.** One check per statement. No annotations except `@unlabelled("allow")` on request. Fix each problem a refused save lists and retry; when a fix changes what the rule stops or whom it covers, get a new yes first.
