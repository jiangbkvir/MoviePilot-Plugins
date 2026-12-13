# MoviePilot-Plugins

个人 MoviePilot V3 插件仓库，用于集中维护自开发插件。仓库只维护 V3 插件实现与
`package.v3.json`，不再提供 V1/V2 插件目录或旧版索引。

## 插件列表

| 插件 ID | 名称 | 版本 | 说明 |
| --- | --- | --- | --- |
| `UnCrossSeedChecker` | 未辅种检查器 | `3.2.0` | 按 `pieces_hash` 查询本地种子在多个目标站点的收录与缺失情况，并支持自动下载辅种。 |
| `GGPTMedalBuyer` | GGPT勋章购买 | `3.0.0` | 自动续购 7 天有效的 GGPT 勋章。 |
| `TangLottery` | 不可躺自动抽奖助手 | `3.1.0` | 自动拆解不可躺抽奖任务，支持认证预检、结果对账和错误分类。 |
| `ForumRssMonitor` | 论坛动态监控 | `3.0.0` | 监控论坛 RSS/Atom 动态和蜂巢 API，推送最近 24 小时新帖。 |
| `PlayletLottery` | PlayLet自动抽奖助手 | `3.0.0` | 按每日目标次数自动拆解并执行 PlayLet 抽奖。 |
| `ScriptRunner` | 定时脚本运行 | `3.0.0` | 按 cron 执行 Python 脚本或 curl 接口任务，并记录结果和通知。 |

## 仓库结构

```text
MoviePilot-Plugins/
├── icons/                         # 插件图标
├── package.v3.json                # V3 插件索引
├── plugins.v3/                    # V3 插件源码
│   ├── forumrssmonitor/
│   ├── ggptmedalbuyer/
│   ├── playletlottery/
│   ├── scriptrunner/
│   ├── tanglottery/
│   └── uncrossseedchecker/
└── tests/v3/                      # V3 聚焦测试
```

本仓库不再维护 `package.json`、`package.v2.json`、`plugins/` 与 `plugins.v2/`。

## 安装使用

1. 在 MoviePilot 中进入插件仓库设置，添加当前 GitHub 仓库地址。
2. 保存并刷新插件市场。
3. 在插件市场安装所需插件。
4. 进入插件配置页填写必要参数并启用插件。

MoviePilot V3 会读取 `package.v3.json` 和 `plugins.v3/`。插件条目声明
`system_version: ">=3.0.0"`，仅支持 V3 宿主。

## 开发约定

- 插件主类继承 `app.sdk.plugin._PluginBase`，源码位于
  `plugins.v3/<插件类名小写>/__init__.py`。
- 优先使用 `app.sdk.*`、`app.db.oper.*` 等稳定接口，不新增 `app.core.*`、
  `app.helper.*`、`app.utils.*` 旧路径依赖。
- 插件 API 通过 `get_api()` 声明，路径写相对路径，例如 `/run`。
- `plugin_version`、`package.v3.json` 的 `version` 和最新一条 `history`
  必须保持一致，历史按语义版本降序排列。
- 每个插件目录维护独立 `README.md`，说明配置与使用方式。
- 本地校验优先在真实 MoviePilot V3 环境中导入插件，再执行针对性测试。

## 本地校验

```bash
python3 -m compileall plugins.v3
git diff --check
```

在 MoviePilot V3 容器内执行测试：

```bash
cd /tmp/mp-plugins-v3
python -m unittest discover -s tests/v3 -v
```
