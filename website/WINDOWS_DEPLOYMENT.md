# 知据：Windows Server 原生部署与恢复

本方案面向 **Windows Server 2022 或更新版本、单机、一个网站实例**。使用原生 Python 3.12、Caddy 和 Windows 任务计划程序，无需 Docker。下面的操作只应在准备好的服务器专用目录执行。

**当前交付的是部署准备包，不代表已经上线。** 本地验证覆盖脚本语法、进程约束以及临时目录中的备份恢复；没有在用户电脑安装服务、注册任务、修改防火墙或申请证书。真实服务器重启、账户权限、HTTPS、邮件、恢复后的完整业务流程与并发容量仍须现场验收。

## 1. 架构与目录

```text
浏览器 → https://真实域名:443 → Caddy → 127.0.0.1:8767 → Python 网站
```

两个任务 `Zhiju-Website`、`Zhiju-Caddy` 在系统启动时运行，身份为内置 **LOCAL SERVICE**。每个任务运行一个监督进程；子进程异常退出后约 15 秒重试，监督进程异常由任务计划程序每分钟重试、最多 20 次。系统启动触发不需要用户登录。任务不是 Windows 服务管理器中的服务，不提供 SCM 服务依赖或无限次监督进程恢复。

网站只运行一个进程，任务状态仍在进程内。不要增加 workers 或同时启动本机桌面启动器。单机只允许一组固定任务和端口：80、443、8767、2019。维护停机可能中断正在核验的任务，应先等待任务完成。

建议目录：

| 路径 | 用途 |
| --- | --- |
| `C:\Zhiju\app` | 部署包解压后的代码、`.venv`、Caddy 程序 |
| `C:\ProgramData\Zhiju\instance.json` | 网站配置，可能含 SMTP 和阅读笔记模型密钥 |
| `C:\ProgramData\Zhiju\data` | 全部账户、订单、客户材料、报告和邮箱密钥 |
| `C:\ProgramData\Zhiju\caddy-data` | TLS 证书与私钥 |
| `C:\ProgramData\Zhiju\logs` | 网站与 Caddy 日志，各 10 MiB、保留 5 份轮换文件 |
| `C:\ProgramData\Zhiju\control` | 运行锁及停机标记，不作为业务数据恢复 |
| `C:\ProgramData\Zhiju-backups` | 包含客户资料与密钥的完整私有快照 |

脚本拒绝符号链接和目录联接；数据必须与代码分离。安装时，专用代码目录设为管理员/SYSTEM 可写、LOCAL SERVICE 可读执行；实例和归档目录限这三个身份访问。LOCAL SERVICE 是机器内共享身份，本方案适合独立专用服务器，不提供不同本机服务之间的强隔离。

## 2. 服务器准备

1. 安装 **64 位 Python 3.12，选择为所有用户安装**，例如 `C:\Program Files\Python312\python.exe`。不要使用 WindowsApps 占位程序或位于管理员个人目录下的 Python，否则 LOCAL SERVICE 可能无法运行虚拟环境。
2. 将校验过哈希的部署包解压到 `C:\Zhiju\app`。不要上传私人资料目录、现有 `.venv`、运行数据或本机配置文件。
3. 从 [Caddy 官方下载页](https://caddyserver.com/download)取得 Windows amd64 标准可执行文件，按发布方说明校验，存为 `C:\Zhiju\app\deploy\windows\bin\caddy.exe`；必要时先新建 `bin`。记录下载版本和 SHA-256，保留安装包。
4. 域名 A/AAAA 记录指向该服务器实际公网地址。没有可用 IPv6 就不要配置指向别处的 AAAA。
5. 在云防火墙/安全组和 Windows 防火墙放行入站 TCP **80、443**；网站后台 **8767** 和 Caddy 管理口 **2019** 保持仅回环。管理员远程访问按实际网络限制来源。HTTP/3 的 UDP 443 是可选项，不影响本方案的 TCP HTTPS。
6. 服务器须能出站访问 DNS、证书签发方的 HTTPS；安装依赖时能访问可信 Python 包源。脚本不代为更改防火墙或购买资源。

Caddy 的自动 HTTPS 依赖真实域名和证书挑战可达性，见 [官方说明](https://caddyserver.com/docs/automatic-https)。Windows 平台的运行方式参考 [Caddy 文档](https://caddyserver.com/docs/running#windows-service)，任务身份参考 [Microsoft 任务计划主体说明](https://learn.microsoft.com/en-us/powershell/module/scheduledtasks/new-scheduledtaskprincipal)。

## 3. 首次配置与安装

以管理员身份打开 Windows PowerShell，进入部署目录。使用自己的实际域名替换示例；脚本会拒绝 `example.com` 示例地址、HTTP、额外路径和显式端口。

```powershell
Set-Location -LiteralPath 'C:\Zhiju\app'
$Python = 'C:\Program Files\Python312\python.exe'
.\deploy\windows\manage.ps1 -Action Configure -PythonPath $Python -BaseUrl 'https://cite.your-domain.cn'
```

首次配置要求实例目录为空，不覆盖已有数据。默认实例目录为 `C:\ProgramData\Zhiju`；若使用另一专用目录，每条后续命令都必须带相同的 `-InstanceRoot 'D:\Zhiju-state'`。

检查并按需编辑 `instance.json` 的 `environment` 对象。所有值使用 JSON 字符串：

```json
{
  "SITE_BASE_URL": "https://cite.your-domain.cn",
  "SITE_DATA_DIR": "C:\\ProgramData\\Zhiju\\data",
  "SITE_REGISTRATION_OPEN": "false",
  "SITE_MAX_ACCOUNTS": "50",
  "SITE_STORAGE_GB": "10",
  "SITE_SUBSCRIPTIONS_ENABLED": "true",
  "SITE_MAX_SAVED_JOBS": "200",
  "SITE_MANUAL_PAYMENT_CONTACT": "",
  "SITE_MANUAL_PAYMENT_INSTRUCTIONS": "",
  "SITE_SUBSCRIPTION_CATALOG": "",
  "SITE_NOTES_AI_ENABLED": "false",
  "SITE_NOTES_API_BASE": "https://api.deepseek.com",
  "SITE_NOTES_API_KEY": "",
  "SITE_NOTES_MODEL": "deepseek-flash",
  "SITE_TRUSTED_PROXY_IPS": "127.0.0.1,::1"
}
```

这是完整配置中 `environment` 部分的示例，不要用它替换整个文件。保持回环代理白名单；不要填 `*`。

订阅默认套餐为 **早期测试价 19.90 元 / 30 天 / 10 个新项目、100 篇 PDF、100 条原文查找**，采用人工收款、核对后开通；不是自动扣费。`SITE_MAX_SAVED_JOBS=200` 是每账户保存任务数的上限，不是每期新建额度。上线前在 `SITE_MANUAL_PAYMENT_CONTACT` 填写真实对客联系方法；可在 `SITE_MANUAL_PAYMENT_INSTRUCTIONS` 填写联系、申请编号和处理时效说明。这两项会展示给客户，初始留空，不能将空配置视为收款渠道已经就绪。

`SITE_SUBSCRIPTION_CATALOG` 留空使用上述默认套餐。如使用自定义套餐，将它设为受控 JSON 文件的绝对路径，格式、开通和到期规则见 [订阅与人工收款说明](SUBSCRIPTIONS.md)。若目录文件放在实例目录外，需另外备份；本工具完整快照自动包含实例 `data` 内的文件，建议将自定义目录保存在 `C:\ProgramData\Zhiju\data\subscription-catalog.json`，并先验证服务账户可读取。套餐生效不代表付款已到账，运营者必须实际核对收款记录。

邮箱配置沿用 [EMAIL_SETUP.md](EMAIL_SETUP.md)，将对应 `SITE_*` 字符串加到 `environment`。不要把密码放进命令历史、聊天或部署包。

PDF 导入后默认可生成本机原文摘读。可选的“跳读＋问读”AI 整理需按 [READING_NOTES.md](READING_NOTES.md) 配置服务商、模型和密钥；初始保持关闭。启用时会向所配置服务商发送取样文字，须先核对客户说明、处理范围和费用。升级旧实例时只在现有 `environment` 增补相关字段，不要覆盖整个配置或数据目录。

```powershell
.\deploy\windows\manage.ps1 -Action Install -PythonPath $Python
.\deploy\windows\manage.ps1 -Action Operator -Username your_operator
.\deploy\windows\manage.ps1 -Action Start
.\deploy\windows\manage.ps1 -Action Check
.\deploy\windows\manage.ps1 -Action Check -Public
```

只有 `Install` 会创建/使用 `.venv` 并下载安装依赖、调整专用目录权限和注册两个启动任务；不会自动启动网站。`Operator` 在服务对应的数据目录创建运营者账户并交互询问密码。`Start` 的成功只表示发出了启动请求；等几秒后用 `Check` 验证，首次申请证书可能更久。

`Check` 检查计划任务、监督进程和携带正确 Host 的回环健康接口；`Check -Public` 另外使用正常 TLS 校验访问域名健康接口。从另一台电脑/手机访问同一域名仍是必须的公网连通性验收。任务正在运行时 `LastTaskResult` 可能为 `267009`（十六进制 `0x41301`），应结合健康结果判断。

若服务器的执行策略拒绝脚本，先按单位策略审查和批准脚本。可以对已验证的下载文件执行 `Unblock-File`；不要求全局放宽执行策略。

## 4. 日常运行、修改配置与故障检查

```powershell
.\deploy\windows\manage.ps1 -Action Stop
# 在停机后编辑 instance.json 或更新经过审核的代码。
.\deploy\windows\manage.ps1 -Action Start
.\deploy\windows\manage.ps1 -Action Check -Public
Get-Content -LiteralPath 'C:\ProgramData\Zhiju\logs\website.log' -Tail 80
Get-Content -LiteralPath 'C:\ProgramData\Zhiju\logs\caddy.log' -Tail 80
```

`Stop` 写入停机标记：网站等待请求正常结束，Caddy 使用本机管理口停止；默认等待最多 120 秒。超时就报错，后续备份不会执行，不会为了复制数据强杀进程。停机标记持续保留，因此手工停止后，即使机器重启也保持停止，直到执行 `Start`。

监督进程使用 Windows Job Object 约束子进程，强制结束监督进程时其子进程也会结束。这是异常收尾措施，不能代替 `Stop` 的正常停机。不要用任务计划程序的“结束”按钮作为常规维护方式。

启动失败先检查：机器级 Python 权限、Caddy 程序路径、目录是否有联接、域名解析、端口冲突、实例配置、任务计划程序历史和日志。没有自动磁盘告警或外部可用性告警；需要另行安排监控。日志可能带请求故障上下文，不能直接公开。

## 5. 一致性备份与恢复演练

选择无活动核验时段运行：

```powershell
.\deploy\windows\manage.ps1 -Action Backup
```

备份会记录原运行状态、正常停止两项进程，在持有排他锁时复制完整 `data`、Caddy 证书状态、配置和 Caddyfile，写入逐文件 SHA-256 清单，再恢复原先运行的进程。停止或复制失败会报错；不完整目录带 `.incomplete` 后缀，不得作为完成备份使用。最后再次运行 `Check -Public`。

每次备份使用独立名称，不会覆盖旧快照。备份目录可以用 `-BackupDirectory 'D:\Zhiju-backups'` 指定，必须是独立空目录或本工具已标记的归档目录。脚本不删除旧备份，也不自动复制到异地；应把完成快照复制到第二个访问受控、加密的存储位置，并检查空间。哈希用于发现损坏，不能证明来历未知的备份可信。

恢复只写入**全新目录**，检查哈希并拒绝路径穿越、符号链接和覆盖生产数据。例如将打印出的实际快照路径填入：

```powershell
.\deploy\windows\manage.ps1 -Action Restore `
  -Snapshot 'C:\ProgramData\Zhiju-backups\zhiju-实际日期时间-实际编号' `
  -RestoreDirectory 'C:\ProgramData\Zhiju-restores\rehearsal-01'
```

恢复命令保持正式网站运行，先产生可检查的恢复副本。它**不会自动切换网站数据目录**；恢复副本里的 `instance.json` 仍记录原服务器路径，不可直接启动。演练应在另一台隔离的 Windows 主机安装相同版本，先创建它自己的配置，停机后把恢复副本的 `data` 内容放入该主机空白实例数据目录，再验证账户、订单、文档和报告。隔离机使用自己的测试域名/TLS配置，禁止与正式实例竞争端口或共享目录。

如要正式恢复，先完成隔离验收、保存当前现场备份，再在维护窗口停机切换；保留原数据目录以便退回。不要把待验证快照直接覆盖生产数据库，或只复制 SQLite 主文件而遗漏 WAL、客户文件、邮箱密钥和交付版本。

## 6. 上线与更新验收

首次先保持注册关闭；在受控测试时段临时打开注册并重新启动，创建两个测试客户和一名运营者，使用虚构论文完成：

- 注册登录、权益检查、上传、核验、人工复核、订单交付和下载。
- 只上传 PDF 即可看到阅读笔记状态、原文证据与原页链接；无文字层应明确提示，连续上传或刷新不能重复触发模型费用。
- 客户 B 不能读取客户 A 的任务、材料、订单、报告；旧版交付报告保持原内容。
- 域名 HTTPS 证书有效，HTTP 跳转 HTTPS，后台 8767/2019 从公网不可访问。
- 不同外部用户经过 Caddy 后分别限流，伪造转发头不能改变真实客户端身份。
- 手工 Stop/Start、子进程异常恢复、服务器真正重启后，运行与数据符合预期。
- 完整备份、隔离恢复、恢复副本的登录和文件下载；启用邮件时真实收发验证码和密码找回。
- 对预期用户规模做真实文件和并发测试，记录耗时、排队、失败率、CPU、内存、磁盘增长。

通过后才持续开放注册。当前没有测得的承诺并发量，增加内存不能消除单进程队列与文件处理限制。扩大公开上传范围前仍需文件处理隔离、超时、告警、资料删除/留存流程与运营规则。

更新前保留旧代码包与依赖版本记录，执行完整备份；停止服务后再替换代码。重新运行 `Install` 更新依赖及任务定义，再 `Start` 和验收。代码包不覆盖 `ProgramData` 数据和配置。数据库结构改变时，先验证旧版本兼容性，必要时在新目录恢复升级前快照，不要盲目退回旧程序读取新结构。
