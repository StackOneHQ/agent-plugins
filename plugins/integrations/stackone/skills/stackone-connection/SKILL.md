---
name: stackone-connection
description: Use when the user wants to connect or link an account, reconnect a broken or expired connector, choose between a connector's profiles before linking, or verify that a newly linked account works. Covers linking, reconnection, profile choice, and link diagnosis. Not for running a provider action on an already-working account.
---

# Connecting and setting up accounts

Linking an account, repairing a broken one, picking the right connector profile, and confirming a
new link all change account state. Each writes with the signed-in user's own permissions, so read
the current state first, make the one change that is needed, and make no write when the state you
want already holds.

If this session has no connector-profile or account-linking tools (such as `stackone_get_connector_profiles` or `stackone_link_account`), linking is not available here: tell the user to link the account in the StackOne dashboard at app.stackone.com, and do not attempt the steps below.

## Read before you write

Find the thing before you touch it, and stop if it is already right.

- A profile: `stackone_get_connector_profiles {connector_key: ["<provider>"]}`, or `stackone_get_connector_profiles {id}` for one profile. `connector_key` is a list.
- An account: `stackone_get_accounts {connector_key: ["<provider>"], expand: "connector,connector_profile"}`, or
  `stackone_get_accounts {id, expand: "connector,connector_profile"}` for one account.

If the account is already linked and authenticated, or the profile already enables the action, say
so and change nothing.

## Pick the profile deliberately

A connector can have several profiles (for example a production and a sandbox one), and each links
through different credentials and enables different actions.

- List them with `stackone_get_connector_profiles {connector_key: ["<provider>"]}`. If more than one is active,
  tell the user how they differ (name, environment, enabled action count) or ask what they need
  before linking.
- Start the link with the chosen profile's `id`, passed as `connector_profile_id`. A bare
  `provider` binds to the connector's default profile and makes the choice silently, so pass
  `connector_profile_id` whenever more than one profile fits.

```
stackone_link_account { connector_profile_id: "<the profile's id>", label: "Prod CRM" }
```

## Linking is one step

`stackone_link_account` returns the auth link synchronously, but the account exists only after the
user finishes in the browser. There is no status-poll tool.

1. Before starting the link, read `stackone_get_accounts {connector_key: ["<provider>"]}` and note
   the account ids it returns.
2. `stackone_link_account { connector_profile_id | provider }` returns
   `{ auth_link_url, expires_at, provider, connector_profile_id, next_steps }`. Give the user the
   `auth_link_url` to open and relay `next_steps`.
3. As soon as the user says they are done, or a read already shows a new account, run the same read
   once more, without waiting to be asked and without repeating it after it shows the account. The
   new account is the id that was not in the first read. Confirm success from that new id, never
   from the fact that you started the link or from an account that was already there.
4. Then test the account yourself instead of asking the user to check it: find one of its read
   actions with `stackone_search_actions` and run it with `stackone_execute_action`, passing the
   new id as `stackone_account_id`. Report what it returned, or the error the tools show and the
   cause it names. Never run a write or delete action to test.

## Reconnect a broken account; do not replace it

How you reconnect an expired or deauthorized account depends on the tools this session has. A
repair tool brings the same account back; a fresh link adds a new account beside the broken one.

- Read the broken account with `stackone_get_accounts {id, expand: "connector,connector_profile"}`.
  Its `connector_profile_id` is the profile it links through. When that is null, choose the profile
  as in "Pick the profile deliberately" above.
- If the session has a tool that reconnects or repairs an existing account by its id (for example
  `stackone_relink_account`), use it on the broken account's `id`.
- Only when no such tool exists, start a fresh link through the profile the account already uses.
  `stackone_link_account` has no `account_id` input, so it creates a new account through that
  profile and leaves the broken one as it is:

```
stackone_link_account { connector_profile_id: "<the broken account's profile id>" }
```

Do not delete the old account first, and do not start a bare `provider` link when more than one
profile exists for the connector. Confirm the repair by re-reading the account (after a fresh link,
the new one) and checking its status.

## Diagnose a new or suspect link from evidence

When a link looks wrong, run the actual reads and report which work and which fail, rather than
guessing.

- Find the account's read actions and run one: `stackone_search_actions`, then
  `stackone_execute_action { action_id, stackone_account_id }`. Use a read action to test a read;
  never run a write or delete to probe.
- If the account authenticates but one read fails, the link is working and the gap is a
  provider-side permission. Quote the provider's own error and recommend the minimal fix (for
  example granting a view-level scope), not reconnecting, relinking, or replacing the account.
- Recommend reconnecting only when the evidence shows the account itself is not authenticated.

## No collateral writes

Stay inside what the user asked. Do not delete accounts, change a profile's actions, suspend or
re-enable accounts, message anyone other than the user, or run any write or delete action to test a
read. When a step would change state the user did not ask about, stop and ask first.

## Finish

Tell the user the state that now holds and how you confirmed it: the account that is linked and its
status from the read-back, and the profile it linked through. If an action remains with the user
(opening the auth URL, granting a provider-side permission), say what it is. Report what you did not
do when you chose not to.

Once a read on the account succeeds, ask in one sentence whether the user wants to connect it to their
AI client. Only ask; change nothing until they say yes.
