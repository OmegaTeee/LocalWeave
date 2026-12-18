# LocalWeave Stdio Bridge (`bridge/`)

Node ESM stdio MCP server that aggregates LocalWeave's HTTP-proxied MCP servers into a single stdio endpoint for desktop and IDE clients.

## Setup

```bash
cd bridge
npm install
node --check localweave-bridge.js
node --test bridge-result.test.js
```

## Environment Variables

| Variable | Default | Description |
| --- | --- | --- |
| `LOCALWEAVE_URL` | `http://127.0.0.1:9100` | LocalWeave router base URL |
| `CLIENT_NAME` | `claude-desktop` | Client identifier sent via `X-Client-Name` / `X-Client-ID` |
| `TOOL_DISCLOSURE` | *(from router)* | Override `full` or `progressive` disclosure mode |
| `TIER1_SERVERS` | *(from router)* | Comma-separated servers loaded initially in `progressive` mode |
| `SERVERS` | *(all)* | Optional comma-separated server allowlist |
| `EXCLUDE_TOOLS` | *(none)* | Comma-separated prefixed tool names to hide |
| `MINIFY_SCHEMAS` | `true` | Strip `description`, `title`, `examples`, `default`, `$defs` from `inputSchema` |
| `DESC_MAX_LENGTH` | `200` | Word-boundary truncation limit for tool descriptions (`0` = unlimited) |
