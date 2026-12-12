# 定时脚本运行

MoviePilot V3 插件，用于集中管理需要定时执行的 Python 脚本和 curl 接口任务。适合把一些零散的自动化脚本放到 MoviePilot 中统一定时、记录和通知。

## 功能说明

- 支持多个任务，每个任务独立启用、定时和执行
- 支持 `py` 和 `接口` 两种任务类型
- `py` 类型会把脚本写入临时 `.py` 文件后执行
- `接口` 类型填写完整 curl 命令，插件解析后使用 curl 执行
- 支持任务超时控制
- 支持执行历史记录，默认保留最近 50 条
- 支持成功、失败、超时、跳过记录
- 支持执行完成后发送 MoviePilot 通知
- 同一任务未结束时再次触发会跳过，避免重复执行
- 使用 Vue 页面管理任务，支持在同一页面新增、编辑、保存、删除和立即执行

## 安装方式

在 MoviePilot 插件仓库设置中添加当前 GitHub 仓库地址，刷新插件市场后安装 `定时脚本运行`。

本插件目录为：

```text
plugins.v3/scriptrunner
```

最低系统版本为 `>=3.0.0`，当前版本为 `3.0.0`。

## 配置说明

全局配置：

| 配置项 | 说明 |
| --- | --- |
| 启用插件 | 开启后注册所有已启用任务的 cron 服务 |
| 发送通知 | 开启后任务执行完成会推送通知 |
| Python 命令 | 默认 `/opt/venv/bin/python` |
| Curl 命令 | 默认 `/usr/bin/curl` |

任务配置：

| 配置项 | 说明 |
| --- | --- |
| 启用任务 | 是否注册该任务的 cron 服务 |
| 任务名称 | 用于记录和通知展示 |
| 执行 cron | 标准 crontab 表达式，例如 `0 8 * * *` |
| 执行类型 | `py` 或 `接口` |
| 脚本配置 | 自动从脚本中的 `MP_SCRIPT_CONFIG` 配置块解析并回显 |
| 脚本输入框 | Python 代码或完整 curl 命令 |

## 页面操作

- 点击 `新增任务` 会立即创建一张任务卡片
- 在任务卡片中直接编辑任务名称、cron、类型和脚本内容
- 点击 `保存配置` 后写入 MoviePilot 插件配置并刷新任务服务
- 点击 `保存并执行` 会先保存当前配置，再后台执行当前任务
- 点击 `删除任务` 会移除任务并保存到配置

## Python 脚本配置同步

如果 Python 脚本中包含以下配置块，插件会自动解析并在任务配置页回显字段：

```python
# MP_CONFIG_START
MP_SCRIPT_CONFIG = {
    "table_id": 16,
    "round_limit": 3,
    "enabled": True
}
# MP_CONFIG_END
```

在任务配置页修改这些字段并保存后，插件会把新值同步写回脚本内容中的 `MP_SCRIPT_CONFIG` 对象。脚本本地执行时仍然只是普通 Python 对象，不需要导入 MoviePilot：

```python
config = MP_SCRIPT_CONFIG

TABLE_ID = config.get("table_id", 16)
ROUND_LIMIT = config.get("round_limit", 1)
```

支持的字段类型：

- `bool`：显示为开关
- `int` / `float`：显示为数字输入框
- `str`：显示为文本输入框
- `dict` / `list`：显示为多行 JSON 输入框

插件只会修改 `# MP_CONFIG_START` 和 `# MP_CONFIG_END` 之间的 `MP_SCRIPT_CONFIG`，不会扫描或改写脚本中的其它对象。

## Python 脚本输出协议

脚本不需要导入 MoviePilot，也不要直接调用 MoviePilot 通知 API。插件只读取 stdout/stderr，因此脚本本地运行也不会因为缺少 MoviePilot 环境报错。

如果 stdout 最后一条非空行是以下 JSON，插件会按协议解析：

```python
import json

print(json.dumps({
    "_mp_script_result": True,
    "status": "success",
    "title": "任务执行完成",
    "summary": "同步完成，共处理 10 条数据",
    "detail": "这里可以放详细执行结果",
    "notify": True
}, ensure_ascii=False))
```

字段说明：

| 字段 | 说明 |
| --- | --- |
| `_mp_script_result` | 必须为 `true` 才启用协议解析 |
| `status` | `success`、`failed`、`warning` |
| `title` | 通知标题 |
| `summary` | 执行记录摘要 |
| `detail` | 通知正文补充 |
| `notify` | `false` 时本次不推送通知 |

如果最后一行不是协议 JSON：

- stdout 最后一条非空行作为摘要
- stdout 为空时使用 stderr
- 退出码 `0` 视为成功，非 `0` 视为失败

## 接口任务写法

接口任务填写完整 curl 命令，例如：

```bash
curl -s 'https://example.com/api/check' \
  -H 'accept: application/json'
```

插件会使用 `shlex` 解析 curl 命令，并用配置中的 Curl 命令执行。插件不会通过 shell 执行脚本。

## 常见问题

### 为什么脚本里不直接调用 MoviePilot 通知方法？

为了让脚本可以脱离插件独立运行。脚本只需要输出文本或协议 JSON，通知、记录和状态解析都由插件负责。

### 为什么改成 Vue 页面？

MoviePilot 原生静态页面按钮只能传固定参数，不能读取页面里实时编辑的输入值。这个插件需要动态多任务卡片，所以改为 Vue 页面统一完成新增、编辑、保存、删除和执行。

### cron 无效会怎么样？

插件会记录中文日志，并跳过该任务的定时服务注册，不影响其他任务。

### curl 命令能执行 shell 管道吗？

不能。插件只解析并执行 curl 参数，不走 shell，因此不支持 `|`、`&&`、重定向等 shell 语法。
