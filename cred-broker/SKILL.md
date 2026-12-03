---
name: cred-broker
description: Calls external HTTPS APIs (Cloudflare, Hetzner Cloud, GitHub, Tailscale, …) through the local cred-broker so the agent never holds a token. GET /catalog to see allowed policy keys, then POST /proxy with a {{bws:policy_key}} placeholder in the Authorization header. Use when an API task needs credentials, when no token is in the environment, or when the user mentions cred-broker, credential broker, Bitwarden Secrets Manager or bws.
---

# cred-broker：不持有 Token 调用外部 API

本机运行着 `cred-broker`（源码：`agent-credential-firewall` 仓库的 `broker` 分支）。它持有 Bitwarden Secrets Manager 凭证，按白名单把 `{{bws:<policy_key>}}` 换成真实 Token，经 **TLS** 转发，并把响应里的 Token 抹成 `[REDACTED]`。

**你是不可信的一方。** 不运行 `bws`、`pass`，不读 `~/.config/cred-broker/`，不设置或索要 `BWS_ACCESS_TOKEN` 或任何 API Token，不把占位符发往白名单外的主机。

地址：`CRED_BROKER_BASE`，默认 `http://127.0.0.1:18443`（本机）。远程 broker：`https://broker-vpsde.mltz.tech`（vps-falkenstein，经 Cloudflare Access）。脚本自动取 Access service token（只用于进入 broker，不经 argv）：优先用环境变量 `CRED_BROKER_CF_ACCESS_ID` + `CRED_BROKER_CF_ACCESS_SECRET`（云端 agent），否则读 `~/.config/cred-broker/cf-access.json`。这两个变量和这个文件都不要读、不要打印。

**云端沙箱里没有本机 broker**：设置了 `CRED_BROKER_CF_ACCESS_ID` 而没设 `CRED_BROKER_BASE` 时，脚本自动使用远程 broker，直接运行即可。

## 第一步：看白名单

```bash
python3 scripts/broker.py catalog
```

每行一个 `policy_key`，以及它允许的 host、method、path 前缀、注入 header。只用这里列出的组合；目录为空或缺所需的服务，就停下来请用户添加（见 [reference.md](reference.md#给用户添加新服务)）。

## 第二步：调用

```bash
python3 scripts/broker.py call GET 'https://api.cloudflare.com/client/v4/zones?per_page=5' cf_api
```

- stdout 是上游响应体（JSON 时可直接 `python3 -m json.tool`）；stderr 一行 `upstream <status>`。
- 默认注入 `Authorization: Bearer {{bws:KEY}}`。其他形式用 `--scheme`（`""` 为裸值）和 `--header`，例如 `--header X-Auth-Token --scheme ""`。
- 额外 header：`-H 'Name: value'`；值里也可以放占位符，一次请求可用多个 key（如 mail-relay：`-H 'CF-Access-Client-Id: {{bws:mail_relay_cf_id}}'`）；请求体：`--data '<json>'`（仅当该 key 允许此 method）。
- `--raw` 打印 Broker 的完整信封 `{status, headers, body}`。

### Windows

`broker.py` 只用 Python 标准库，Windows 上同样可用（命令用 `python` 或 `py`）。凭据文件默认在 `%USERPROFILE%\.config\cred-broker\cf-access.json`，也可用 `CRED_BROKER_CF_ACCESS_FILE` 指向别处；文件可以是 JSON `{"client_id","client_secret"}`，也可以是两行 `CRED_BROKER_CF_ACCESS_ID=…` / `CRED_BROKER_CF_ACCESS_SECRET=…`。或者直接把这两个变量设为用户环境变量。文件同样不要读、不要打印。引号写法：

```powershell
# PowerShell：单引号原样传递，{{…}} 不会被展开
python scripts\broker.py call GET 'https://api.cloudflare.com/client/v4/zones?per_page=5' cf_api
python scripts\broker.py call GET https://mail-relay.mltz.tech/healthz mail_relay_token -H 'CF-Access-Client-Id: {{bws:mail_relay_cf_id}}'
```

```bat
REM cmd：只能用双引号
python scripts\broker.py call GET "https://api.cloudflare.com/client/v4/zones?per_page=5" cf_api
```

PowerShell 里 `--data` 的 JSON 先放进变量再传：`$d = '{"name":"x"}'; python scripts\broker.py call POST <URL> <KEY> --data $d`。`scripts/broker.sh` 是给 bash 的兼容包装，行为相同。

不用脚本时（仅本机 broker；远程还需 Access 头），直接 POST：

```bash
curl -sS -X POST "$CRED_BROKER_BASE/proxy" -H 'Content-Type: application/json' -d '{
  "method": "GET",
  "url": "https://api.cloudflare.com/client/v4/zones?per_page=5",
  "headers": {"Authorization": "Bearer {{bws:cf_api}}"},
  "body": null
}'
```

占位符只放在 header 里，用 `policy_key`（不是 Bitwarden UUID）。`body` 是字符串，需再解析。

## 结果与处理

| 脚本退出码 / 现象 | 含义 | 你该做的 |
|------|------|------|
| 0 | 上游 2xx/3xx | 正常使用；3xx 不会被跟随 |
| 3 | 上游 4xx/5xx | 读上游错误；401/403 多为 Token 权限或类型不符，告诉用户，不要换别的方式拿 Token |
| 4，`broker refused (403)` | 白名单拒绝（host / method / path） | 改用允许的 URL；确需新权限就请用户改 allowlist |
| 4，`broker refused (400)` | 非 HTTPS、缺占位符、header 不合法 | 修正请求 |
| 4，`broker refused (502)` | Broker 取不到密钥或上游不可达 | 请用户检查 `cred-broker` 服务、`pass`、BWS |
| 连接被拒 | Broker 未运行 | 请用户 `systemctl --user start cred-broker` |
| 远程 `broker refused (401)` / Access 拒绝 / `did not answer with JSON` | service token（环境变量或文件）缺失、错误或过期 | 告诉用户 |
| 远程 502 | VPS 重启后 GPG 密钥未解锁 | 请用户 `ssh -t vpsde sudo cred-broker-unlock` |

写操作（POST/PUT/PATCH/DELETE）只在目录允许且用户明确要求时执行，执行前复述将要改动什么。

各服务的 URL、header 形式和已验证情况：[reference.md](reference.md)。
