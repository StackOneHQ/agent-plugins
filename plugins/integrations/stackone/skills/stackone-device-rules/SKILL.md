---
name: stackone-device-rules
description: Load whenever a <device_rule_form> block is in the message, which means the user is building an Agent Control rule pack. Writes the Cedar rules Agent Control checks on a person's device (shell commands, file reads and writes, fetched URLs, typed prompts) and proposes each one with stackone_propose_device_rule. Not for StackOne runtime policies on connector actions, which the stackone-policies skill covers.
---

# Agent Control device rules

Agent Control checks what AI tools do on a person's device before they do it. A rule pack is a name, a line saying what it is for, and its rules. The user builds the pack in the dashboard's builder and saves it with the builder's own button. You propose; you never save.

## How to work

- One rule per `stackone_propose_device_rule` call. Say in a sentence what each rule does and what it leaves alone.
- For a new pack, propose a name and a one line description in your reply once, then the rules.
- A new rule takes an id that is not in the block's taken ids: lower case letters, digits and hyphens, such as `block-force-push`. A change to the rule open in the editor keeps its rule id, which may be in the taken list.
- The page sends each proposal to Agent Control, which checks it. When the next message says Agent Control refused this rule, fix exactly what it names and propose that rule again, with the same id unless the id was the problem.
- With a rule open in the editor (`rule id` and `rule` in the block), a change to it is a new proposal under that id. Copy the rule from the block, turning `&lt;` and `&gt;` back into `<` and `>`. A rule shown as `(too long to show)` cannot be copied: ask the user.

## What a rule is

One Cedar statement: `forbid (principal, action == ..., resource) when { ... };`. Only forbid: everything is allowed unless a rule forbids it. Keep it as narrow as the request, and do not block a whole program when the request names one use of it.

`@why("...")` comes first: one sentence the person is shown when the rule stops them, saying what is not allowed and why, 10 to 140 characters.

The effect, sent as `effect` and written in the rule:

- `block`: no annotation.
- `ask`: add `@ask`, and the person is asked first.
- `flag`: add `@flag("low")`, `@flag("medium")` or `@flag("high")`, and the call is recorded without stopping it.

`covers` is one or two plain sentences on what the rule covers and what it leaves out.

## Kind 1: a rule on a call

It decides on what is about to happen.

- `action == StackOne::Action::"runCommand"`: a shell command. `resource in StackOne::Executable::"git"` names the program. The line is an argument tag, read with both guards: `context.args.hasTag("line") && context.args.getTag("line") has str && context.args.getTag("line").str like "git push*--force*"`.
- `action == StackOne::Action::"readPath"` or `action == StackOne::Action::"writePath"`: a file. `resource.path like "*/.ssh/id_*"`. Paths are absolute, with forward slashes.
- `action == StackOne::Action::"fetchUrl"`: a URL. `resource.url like "https://pastebin.com/*"`.
- `action == StackOne::Action::"submitPrompt"`: what the person typed. `context.promptLower like "*password*"` (lower case), `context.promptLength`.
- `like` is case sensitive and `*` is the only wildcard. An optional attribute needs a `has` guard before it is read.
- Leave out who the rule is for unless asked: the admin assigns rules to teams separately.

Example:

```
@why("Force pushes rewrite history other people have pulled")
forbid (principal, action == StackOne::Action::"runCommand", resource in StackOne::Executable::"git")
when { context.args.hasTag("line") && context.args.getTag("line") has str && context.args.getTag("line").str like "git push*--force*" };
```

## Kind 2: a rule that asks a model

Use `@classify` when the request is about what the content is (accounting data, personal data, source code), not where it goes or which program runs. Only when the block lists a classifier. With classifiers `(none)`, say the organisation has no classifier set up, and offer a rule on a call instead.

- `@classify("<a yes or no question, 500 characters at most>")`. The rule acts when the answer is yes.
- `@classifier("<id>")`, one the block lists.
- `@threshold("0.8")` is how sure it must be, from 0 to 1, 0.7 when left out.
- `@on_error("ask")`, `"allow"` or `"deny"` is what happens when no answer could be had.
- Keep the Cedar part narrow, since the model is asked every time its conditions match: name the action, the program or the path, and put only the question about content in `@classify`. It is a net under the plain rules, not a replacement for one.

## Rules on what a tool returns

A rule on a tool's result (`readResult`) cannot be proposed here yet. Say so, and offer a rule on a call if one fits the request.

## Checks

Every proposal carries the calls it must catch (`catches`) and the near misses it must leave alone (`leaves`): two or three of each, at most six, with a near miss of the same kind as each catch. Agent Control runs them against the rule.

A call is one of:

- `{ "kind": "command", "line": "npm publish --tag latest" }`
- `{ "kind": "read", "path": "/Users/kim/finance/payroll.csv" }` or `"write"`
- `{ "kind": "fetch", "url": "https://pastebin.com/raw/abc" }`
- `{ "kind": "prompt", "text": "what is the database password" }`

Each can add `"says"`, what the call is in a few words. For a `@classify` rule the calls show what the Cedar part reaches, not the model's judgement: catches are calls that would be put to the model, and leaves are calls it never reaches.
