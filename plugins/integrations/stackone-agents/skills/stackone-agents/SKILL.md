---
name: stackone-agents
description: Build AI agents that call StackOne-linked accounts using TypeScript SDK, Python SDK, MCP server, or A2A protocol. Use when user asks to "add StackOne tools to my agent", "set up MCP with StackOne", "list employees from BambooHR in my agent", "integrate StackOne with OpenAI", "build a multi-tenant agent", or "use StackOne with LangChain". Supports OpenAI, Vercel AI SDK, Claude, LangChain, CrewAI, PydanticAI. Do NOT use for account linking setup (use stackone-connect) or platform management (use stackone-platform).
license: MIT
compatibility: Requires network access to fetch live documentation. TypeScript SDK requires Node.js and zod>=3.25. Python SDK requires Python 3.9+.
metadata:
  author: stackone
---

# StackOne Agents — AI Integration

## Important

SDK APIs change frequently. Before writing code:
1. For TypeScript: fetch `https://raw.githubusercontent.com/stackoneHQ/stackone-ai-node/refs/heads/main/README.md`
2. For Python: fetch `https://raw.githubusercontent.com/stackoneHQ/stackone-ai-python/refs/heads/main/README.md`
3. For MCP from an AI app (Claude Code, Cursor, ChatGPT): fetch `https://docs.stackone.com/ai-platforms/mcp-server.md`
4. For MCP from your agent code: fetch `https://docs.stackone.com/embed/call-actions/mcp.md`

These sources contain the latest code examples and API surface. Do not rely solely on this skill for code snippets.

When fetching a `docs.stackone.com` page whose URL doesn't already end in `.md`, append `.md` to get it as markdown. `llms.txt` is already plain text, so fetch it as is.

**If any URL in this skill returns 404, or a page doesn't cover what you need** (e.g. an overview page doesn't link the user's framework or app; StackOne reorganizes its docs from time to time):
- For a `docs.stackone.com` page, fetch `https://docs.stackone.com/llms.txt`, which indexes every docs page by title and description. Search it for the page's topic (e.g. "MCP", "AI Platforms", "Agent2Agent", "Claude Code") and use the URL listed there.
- For an SDK README, open the repository instead (`https://github.com/stackoneHQ/stackone-ai-node` or `https://github.com/stackoneHQ/stackone-ai-python`) and find the current README.
- If the docs don't cover the question, say so and suggest contacting StackOne support. Don't invent an answer.

## Instructions

### Step 1: Choose an integration method

| Method | Best for | Language |
|--------|----------|----------|
| **TypeScript SDK** (`@stackone/ai`) | Custom agents with OpenAI, Vercel AI, Claude, Claude Agent SDK | TypeScript/JavaScript |
| **Python SDK** (`stackone-ai`) | Custom agents with OpenAI, LangChain, LangGraph, CrewAI, PydanticAI | Python |
| **MCP Server (AI apps)** | Using StackOne from Claude Code, Claude Desktop, ChatGPT, Cursor and other AI apps with a StackOne sign-in, no code needed | Any (config only) |
| **MCP Server (agent code)** | Agents in any framework with an MCP client (Anthropic SDK, OpenAI Agents SDK, Google ADK, Azure AI Foundry, etc.) | Any |
| **A2A Protocol** | Agent-to-agent communication | Any |

Consult `references/integration-guide.md` for a detailed decision tree.

### Step 2a: TypeScript SDK path

```bash
npm install @stackone/ai zod
```

```typescript
import { StackOneToolSet } from "@stackone/ai";

// Initialize — reads STACKONE_API_KEY from environment
const toolset = new StackOneToolSet();

// Fetch tools for a specific linked account
const tools = await toolset.fetchTools({
  accountIds: ["account-123"],
});

// Convert to your framework's format
const openaiTools = tools.toOpenAI();           // OpenAI Chat Completions
const anthropicTools = tools.toAnthropic();     // Anthropic Claude
const vercelTools = await tools.toAISDK();      // Vercel AI SDK
```

**Tool naming**: `{provider}_{operation}_{entity}` (e.g., `bamboohr_list_employees`)

**Filtering tools**:
```typescript
const tools = await toolset.fetchTools({
  providers: ["hibob", "bamboohr"],    // Only these providers
  actions: ["*_list_employees"],        // Glob pattern matching
  accountIds: ["account-123"],
});
```

**Utility tools** for dynamic discovery:
```typescript
const utilityTools = await tools.utilityTools();
// tool_search — find tools by natural language query
// tool_execute — execute a discovered tool
```

For framework-specific integration code, fetch the GitHub README — it has complete examples for each framework.

### Step 2b: Python SDK path

```bash
pip install stackone-ai
```

Fetch the Python README for usage examples and framework integrations:
`https://raw.githubusercontent.com/stackoneHQ/stackone-ai-python/refs/heads/main/README.md`

The Python SDK supports: OpenAI, LangChain, LangGraph, CrewAI, PydanticAI.

### Step 2c: MCP Server path (no code required)

For using StackOne from Claude Code, Claude Desktop, ChatGPT, Cursor and other AI apps.

The app connects to `https://mcp.stackone.com/mcp` and the user signs in with their StackOne login over OAuth. Each app has its own setup guides, listed under `AI Platforms` in `https://docs.stackone.com/llms.txt` (overview: `https://docs.stackone.com/ai-platforms/overview.md`). Many apps have more than one, named by who is setting up: `organization-admin-setup` for an admin making StackOne available to a team, `organization-user-setup` for someone whose admin has done that, and `personal-setup` for someone on their own StackOne account. Others have a single guide, such as `connect-stackone`. Pick the guide under the app's entries that matches the user's role, or the only one listed, and follow it.

Clients that cannot open a sign-in (CI, scheduled scripts, headless agents) use a token app instead. Fetch `https://docs.stackone.com/ai-platforms/mcp-server.md` and use its token apps section. `claude -p` does not need one: sign in once in an interactive session and later `claude -p` runs reuse it. A token app URL grants access on its own, so treat it like a password and never commit it.

See Example 2 for Claude Code.

### Step 2d: MCP from your agent code

Use this path for frameworks the SDKs don't cover (e.g. Google ADK, OpenAI Agents SDK, Azure AI Foundry) or when you prefer a standard MCP client.

StackOne's MCP server for agent code is at `https://api.stackone.com/mcp`. Every request needs:
- `Authorization: Basic <base64(API_KEY:)>` (append a colon to the API key, then base64 encode)
- `x-account-id: <ACCOUNT_ID>` (switch this per customer for multi-tenant agents; see Step 3)

Fetch the overview first: `https://docs.stackone.com/embed/call-actions/mcp.md`. It links to a setup guide for each supported agent framework (Anthropic SDK, OpenAI Agents SDK, LangChain, Google ADK, etc.). Follow the link that matches the user's framework.

**Testing the MCP connection**: launch MCP Inspector, then add the `Authorization` and `x-account-id` headers in the Inspector UI before connecting (see `https://docs.stackone.com/embed/call-actions/mcp/troubleshooting.md`):
```bash
npx @modelcontextprotocol/inspector https://api.stackone.com/mcp
```

### Step 3: Handle multi-tenant access

For applications serving multiple customers, each with their own connected accounts:

```typescript
// Option 1: Specify at fetch time
const tools = await toolset.fetchTools({
  accountIds: ["customer-123-bamboohr"],
});

// Option 2: Change dynamically
tools.setAccountId("customer-456-bamboohr");
```

The `accountId` maps to a linked account created via the Connect Session flow (see the `stackone-connect` skill for setup).

## Examples

### Example 1: User wants to add StackOne to an OpenAI agent

User says: "I want my OpenAI agent to list employees from BambooHR"

Actions:
1. Confirm they have a StackOne API key and a linked BambooHR account
2. Install `@stackone/ai` and `zod`
3. Fetch tools with `accountIds` and `actions: ["bamboohr_list_employees"]`
4. Convert with `tools.toOpenAI()` and pass to the OpenAI chat completions call
5. Fetch the TypeScript GitHub README for the complete OpenAI example

Result: Working agent that can query BambooHR employees through StackOne.

### Example 2: User wants to set up MCP with Claude Code

User says: "How do I use StackOne MCP in Claude Code?"

Actions:
1. Fetch `https://docs.stackone.com/ai-platforms/anthropic/claude-code/personal-setup.md` (or `organization-user-setup.md` beside it when an admin set StackOne up for them)
2. Walk the user through its `claude mcp add` command, then the `/mcp` sign-in it describes

Result: Claude Code can call StackOne tools directly.

### Example 3: User is building a multi-tenant SaaS

User says: "Each of my customers has their own BambooHR. How do I handle that?"

Actions:
1. Explain the account-per-customer model: each customer links their own BambooHR via Connect Sessions
2. Show how to pass the customer's `accountId` when fetching tools
3. Recommend using `toolset.fetchTools({ accountIds: [customerAccountId] })` per request

Result: Understanding of the multi-tenant pattern with code to implement it.

## Troubleshooting

### Error: "Cannot find module 'zod'"
**Cause**: Missing peer dependency.
- `@stackone/ai` requires `zod` version >=3.25.0 <5
- Run `npm install zod` explicitly

### fetchTools returns empty array
**Cause**: No tools match the filter criteria.
- Check that the `accountId` corresponds to an active linked account
- Verify the provider name in `providers` filter matches exactly (e.g., `bamboohr` not `BambooHR`)
- Try without filters first to see all available tools

### MCP server returns 401
**Cause**: Authentication misconfigured.
- MCP uses Basic auth: `Authorization: Basic base64(api_key:)`
- The `x-account-id` header must reference a valid, active linked account
- Test with MCP Inspector to isolate auth vs. config issues

### SDK version mismatch with framework
**Cause**: Breaking changes between SDK versions.
- Always fetch the latest GitHub README for current compatibility
- Pin specific SDK versions in production
- Check the npm/PyPI changelog for migration guides
