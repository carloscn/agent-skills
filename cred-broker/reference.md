# cred-broker 参考

## 服务速查

| 服务 | 典型 `policy_key` | Host | 注入方式 | 状态 |
|------|------|------|------|------|
| Cloudflare | `cf_api` | `api.cloudflare.com`，path `/client/v4/` | `Authorization: Bearer` | 2026-12-03 实测通过（列 zone） |
| Hetzner Cloud | `hcloud_api` | `api.hetzner.cloud`，path `/v1/` | `Authorization: Bearer` | 未实测（尚无白名单条目） |
| GitHub | `gh_api` | `api.github.com` | `Authorization: Bearer` | 未实测 |
| Tailscale | `ts_api` | `api.tailscale.com`，path `/api/v2/` | `Authorization: Bearer` | 未实测 |

`policy_key` 以 `scripts/broker.sh catalog` 的实际输出为准，上表只是常用命名。

### Cloudflare

```bash
scripts/broker.sh call GET 'https://api.cloudflare.com/client/v4/zones?per_page=50' cf_api
scripts/broker.sh call GET "https://api.cloudflare.com/client/v4/zones/$ZONE_ID/dns_records?per_page=100" cf_api
```

- 响应形如 `{"success":…, "errors":[…], "result":…}`，先看 `success`。
- `GET /client/v4/user/tokens/verify` 只对**用户** Token 有效；账户级 Token 会得到 `401 Invalid API Token`，但其他接口正常。验证账户 Token 用 `/client/v4/accounts/$ACCOUNT_ID/tokens/verify`。

### Hetzner Cloud

```bash
scripts/broker.sh call GET 'https://api.hetzner.cloud/v1/servers?per_page=50' hcloud_api
scripts/broker.sh call GET 'https://api.hetzner.cloud/v1/firewalls' hcloud_api
```

Token 属于某个 Project，只能看到该 Project 的资源。分页看响应里的 `meta.pagination`。

## 给用户添加新服务

以下步骤由**用户**执行（Agent 只给出片段）。追加到 `~/.config/cred-broker/allowlist.toml`：

```toml
[secrets.hcloud_api]
match_bws_key = "<BWS 中该 Token 的 key 名>"
allowed_hosts = ["api.hetzner.cloud"]
allowed_methods = ["GET"]
allowed_path_prefixes = ["/v1/"]
inject_headers = ["Authorization"]
```

然后：

```bash
cred-broker init && systemctl --user restart cred-broker
```

BWS 里存 Token 本体，不带 `Bearer ` 前缀。白名单尽量窄：只开所需 method 和 path 前缀，写权限单独建 key。

## 安全要点（为何这样设计）

- Broker 只向白名单 host 发送带凭证的请求，且只走 HTTPS；不跟随重定向。
- 响应头和响应体中的 Token 明文及其 Base64 形式会被替换为 `[REDACTED]`。
- 2026-12-03 之前的 Broker 构建把 HTTPS 请求以明文发往 443 端口（Cloudflare 返回 `400 The plain HTTP request was sent to HTTPS port`）。若再见到这个错误，说明运行的是旧二进制：停止调用并告诉用户。
