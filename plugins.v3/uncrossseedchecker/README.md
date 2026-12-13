# 未辅种检查器

MoviePilot V3 插件。扫描所选下载器中已完成的种子，计算内容指纹
`pieces_hash`，再逐个目标站点查询收录情况，区分“可辅种”和“可发种”内容，
并提供详情页或站内搜索快捷跳转。

## 版本

- 当前版本：`3.2.2`
- 插件目录：`plugins.v3/uncrossseedchecker`
- 最低系统版本：`>=3.0.0`

## 匹配口径

- `pieces_hash = SHA1(info["pieces"])`：跨下载器、跨站点判断内容是否相同的唯一依据。
- `info_hash = SHA1(bencode(info))`：仅用于定位本地 `.torrent` 文件和页面展示。
- 不使用 `size:name` 去重，也不根据 Tracker 域名猜测“目标站点已有该种子”。
- BitTorrent v2-only 种子没有 `pieces` 字段，会明确标记为不支持，不参与查询。

## 功能特性

- 支持同时选择多个 qBittorrent / Transmission 下载器。
- 只读取已完成种子，保留 `info_hash`、名称、大小、保存路径、comment、Tracker 和来源站点。
- 按 `pieces_hash` 聚合相同内容，同时保留所有本地下载器和来源站点信息。
- 目标站点可多选，并提供“全部启用站点（全选）”选项；留空时同样查询全部启用站点。
- 站点查询结果分为已存在、缺失、查询失败、无凭据、不支持等状态。
- 页面分别列出“可辅种种子”和“可发种种子”，同一内容可同时出现在两个列表中。
- 已命中站点跳转种子详情页；缺失站点跳转站内搜索页；本地 `comment` 有效时优先作为来源链接。
- 可选自动辅种：命中目标站点后自动下载种子，按源保存路径添加并跳过校验直接做种；
  支持自定义标签和重复种子跳过。
- 支持立即运行、TG 命令 `/uncross_seed_check`、`POST /run` 和可选 cron。
- 通知只发送摘要，避免超长消息。

## 站点适配

| 站点类型 | 查询接口 | 凭据 |
| --- | --- | --- |
| 通用 NexusPHP | `POST {站点地址}/api/pieces-hash` | Tracker passkey 或站点 API Key/Token |
| 憨憨 | `POST {站点地址}/nexusapi/pieces-hash` | Tracker passkey 或站点 API Key/Token |
| 好学 / FluxTorrent | `POST {站点地址}/api/v1/crossseed/lookup` | `fxo_` 开头的站点 API Key/Token |
| HDChina | `POST https://api.hdwing.org/v1/comp/pieces-hash` | Tracker passkey 或站点 Key/Token |
| TangPT | `POST {站点地址}/api/pieces-hash` | 请求体 `passkey`，值取自 Tracker passkey 或站点 Key/Token |

通用 NexusPHP 与 TangPT 请求体均为 `{"passkey": "...", "pieces_hash": ["..."]}`，
响应中的 `data` 为 `{pieces_hash: torrent_id}`。每批最多 100 个哈希。

## 凭据来源

1. 优先从本地种子 Tracker URL 的 `passkey`、`pass_key`、`authkey`、`auth_key`
   参数自动提取。
2. 复用 MoviePilot 站点表中的 `apikey` / `token`。
3. Cookie 只用于站点网页访问，不作为 pieces-hash 查询凭据。

没有可用凭据的站点会显示 `no_credential`，不会发起请求，也不会把内容误判为“目标站点没有”。

## 安装与目录映射

1. 在 MoviePilot 插件仓库中添加本仓库地址并刷新插件市场。
2. 安装“未辅种检查器”。
3. 在配置页选择下载器、目标站点和种子文件目录。种子目录会扫描常见挂载点，
   自动列出包含 `.torrent` 的候选目录；可直接从每个下载器的下拉框选择，
   也可以填写自定义路径。
4. 保存后点击“立即运行一次”，或等待 cron / TG 命令触发。

配置页会为每个下载器显示“种子目录”下拉框和“自定义目录”输入框：

```text
qBittorrent 种子目录：/qbittorrent/BT_backup（120 个 .torrent）
Transmission 自定义目录：/transmission/torrents
```

- 下拉框列出自动检测到的目录及 `.torrent` 数量，选择后优先于自定义输入。
- 自动检测会扫描 `/config`、`/downloads`、`/data`、`/qbittorrent`、
  `/transmission`、`/media` 等常见挂载点，最多扫描 3 层；已有配置路径也会纳入检测。
- 未列出的下载器可继续在“其他下载器目录映射（高级）”中按“下载器名=目录”逐行填写：

```text
旧下载器=/data/torrents
```

- Docker 部署时，必须把宿主机上的种子目录挂载到 MoviePilot 容器内，并填写容器内路径。

```yaml
services:
  moviepilot:
    volumes:
      - ./transmission/config/torrents:/transmission/torrents:ro
```

- qBittorrent 文件缺失时会尝试调用 `torrents_export()` 导出种子；该接口需要 qBittorrent
  4.5.0 及以上版本。
- Transmission 没有远程导出接口，未配置种子目录时相关种子会显示“未配置种子目录”，
  无法计算 `pieces_hash`。
- 自动辅种时会把源种子的保存路径传给辅种下载器。该路径必须在两个下载器容器内
  指向同一份数据，否则跳过校验后仍可能因文件缺失而无法做种。

## 配置项

| 配置项 | 说明 |
| --- | --- |
| 启用插件 | 开启插件 |
| 发送通知 | 检查完成后发送摘要通知 |
| 立即运行一次 | 保存配置后后台执行一次，并自动关闭开关 |
| 下载器 | 多选要扫描的下载器 |
| 目标站点 | 多选目标站点；可选择“全部启用站点（全选）”，留空也查询全部启用站点 |
| 种子文件目录 | 按下载器从自动检测目录中选择，或填写容器内自定义路径；高级映射保留“下载器名=目录”格式 |
| 最小种子大小 (GB) | 过滤小于该大小的种子，0 表示不过滤 |
| 定时表达式 | 5 段 cron，例如 `0 3 * * *`；留空仅手动运行 |
| 站点请求间隔 (秒) | 站点批次之间的等待时间，默认 1 秒 |
| 自动辅种 | 对“可辅种”目标自动下载种子并添加任务，默认关闭 |
| 辅种标签 | 添加任务时写入下载器的标签，默认 `MP-未辅种检查器` |
| 辅种下载器 | 自动辅种目标下载器；留空使用“下载器”列表第一个 |

## 自动辅种

- 仅对查询结果为“已存在”的目标站点执行，不会处理缺失、失败或无凭据站点。
- 优先使用站点接口返回的 `download_url`；否则按适配器生成下载链接：
  NexusPHP/TangPT 使用 `download.php?id=&passkey=`，Flux 使用
  `api/v1/crossseed/dl/{id}`。
- 下载时使用站点配置中的 Cookie 和 Referer；Flux 额外携带
  `Authorization: Token`，HDChina 携带 `Authorization: Bearer`，TangPT 通过下载
  链接中的 `passkey` 鉴权。
- 下载完成后重新解析种子并校验 `pieces_hash`，与查询内容不一致时直接失败，不会添加错误任务。
- qBittorrent 会先按目标种子的 `info_hash` 检查是否已存在；Transmission 使用
  `add_torrent_with_status` 的 `torrent-duplicate` 标志识别重复任务。
- 添加时优先复用辅种下载器自身的保存路径，其次使用任意本地来源的保存路径。
- qBittorrent 使用 `is_skip_checking=True` 跳过哈希校验，添加后立即启动并写入标签，
  不再调用 `recheck_torrents`，大量种子场景下不会逐个等待校验。
- Transmission RPC 没有可靠的跳过校验参数，插件会以非暂停状态添加并立即标记为
  “已开始做种”；Transmission 仍可能在后台自行校验，这是下载器限制。
- 同一内容在辅种下载器中已存在时会直接跳过，不会重复添加。
- 旧版本遗留的待校验记录仍会由每分钟轮询服务兼容处理，新任务不再进入该流程。
- 自动辅种失败或跳过不会改变站点查询结论，也不会把内容改判为“目标站点缺失”。
- 页面和通知摘要会记录新增、待校验、已开始做种、失败和跳过数量。

## 结果说明

- **可辅种**：目标站点返回了对应 `torrent_id`，说明站点已有相同内容。点击详情页可下载
  对应种子进行辅种。
- **可发种**：查询成功，但目标站点没有该 `pieces_hash`。点击搜索页确认后，可上传本地
  种子发种。
- **查询失败 / 未知**：认证失败、限流、网络错误、站点异常、响应异常或任务中止。
  这些内容不会进入“可发种”集合。
- **无凭据**：没有 Tracker passkey 或站点 API Key/Token，未发起请求。
- **不支持**：站点接口不存在或不支持 pieces-hash 查询。
- **站点覆盖率**：已命中内容站点组合数 /（本地内容数 × 目标站点数）。

页面按内容提供三个列表：

- **可辅种种子列表**：至少一个目标站点已收录，按可辅种站点数和种子大小降序排列。
- **可发种种子列表**：至少一个目标站点缺失，按可发种站点数和种子大小降序排列。
- **查询未知种子列表**：仅包含失败、无凭据、不支持或中止的查询，不能据此判断缺失。

顶部展示目标站点、可查询站点、无凭据站点、站点覆盖率、可辅种内容、可发种内容、
查询未知和全覆盖内容，以及自动辅种的待校验和已开始做种数量。

## 命令与接口

- TG 命令：`/uncross_seed_check`
- API：`POST /run`（Bearer 认证）
- 定时任务：配置 cron 后注册；留空时不注册

## 常见问题

### 为什么显示“未配置种子目录”

Transmission 没有远程导出种子元数据的接口，必须在“种子文件目录”中提供对应下载器的
种子目录。qBittorrent 在文件缺失时会自动尝试 export，但旧版本 qB 可能不支持。

### 为什么所有种子都显示查询失败

请确认目标站点支持 `/api/pieces-hash` 接口，并且 Tracker passkey 或站点 API Key/Token
有效。401/403 会显示认证失败；404/405 会显示不支持；429/5xx 会有限重试后标记失败。

### 站点返回 200 但没有 data 字段

插件会标记为响应异常，而不是把所有内容判为缺失。请检查站点接口协议或适配器类型。

### 如何检查多个站点

在“目标站点”中多选，或直接选择“全部启用站点（全选）”；留空也会查询全部启用站点。
无凭据站点会单独显示，不会误查。

### 站点查询是否会影响本地种子

默认不会。只有显式开启“自动辅种”后，插件才会下载命中站点的种子并添加到所选下载器；
查询阶段仍然只读取本地元数据并发送 pieces-hash 查询。
