# 知据网站：部署准备与运营交接

> **当前目标平台已改为 Windows Server。请优先阅读 [Windows 原生部署指南](WINDOWS_DEPLOYMENT.md)。** 本文保留 Linux/Docker 备用方案，不用于指导 Windows 原生安装。订阅和人工核款见 [SUBSCRIPTIONS.md](SUBSCRIPTIONS.md)。

## 当前状态

这是可供后续部署的代码包和操作说明。当前用户没有提供服务器或域名，因此没有进行公网发布、购买资源、申请证书或设置收款。

已验证 Compose 配置可解析，打包程序只收集清单内代码并生成哈希清单；本机 Docker 命令可用，但 Docker 引擎未运行，所以**尚未完成容器构建、容器启动和公网 HTTPS 验收**。这三项必须在真实部署环境补验。

适用范围是少量受邀用户、单名或少量运营者处理的人工核验试点。代码按单进程、单副本运行，不能直接扩成多台服务器共享任务目录。付款仍需另行处理；创建或交付核验订单不等于已支付。

## 1. 生成可移交的部署包

在 Windows 项目根目录运行：

```powershell
.\.venv\Scripts\python.exe scripts/package_website.py
.\.venv\Scripts\python.exe scripts/package_website.py --platform windows --output dist/zhiju-windows-v0.5-reading-notes.zip
```

产出：

- `dist/zhiju-website.zip`：网站和核验引擎代码。
- `dist/zhiju-windows-v0.5-reading-notes.zip`：Windows 原生工具与同一网站代码，不含 Linux 容器部署文件。
- `dist/zhiju-website.zip.sha256`：整个压缩包的 SHA-256。
- 包内 `MANIFEST.json`：每个文件的路径、大小和 SHA-256。

脚本采用固定文件名单，缺文件就报错，不会递归打包项目。原论文、PDF、Zotero 库、账户数据库、运行日志、报告、环境文件和密钥均不包含。`deploy/.env.example` 只是无密钥的配置示例。不要把整个原项目文件夹当成部署包上传。

部署包会随源文件更新而变化。修改代码后重新生成；相同源文件重复生成的压缩包应具有相同哈希。

## 2. 服务器需具备的条件

准备 Linux 主机、可用的 Docker Engine 和 Docker Compose，以及一个已指向该主机公网地址的域名。此配置为网站容器设置 2 GiB 内存上限、2 CPU 配额，为代理设置 256 MiB / 0.5 CPU 上限；主机还需要容纳系统和 Docker 的开销。默认站点上传总量限额为 10 GiB，磁盘还需要留出报告、临时文件和备份空间。

只开放网站需要的 80 / 443 端口，管理端口按服务器实际方式设置。Compose 不把 Python 服务的 8767 端口映射到公网。证书自动签发需要域名解析和外部连接均已就绪。参见 [Caddy 自动 HTTPS 文档](https://caddyserver.com/docs/automatic-https)。

下面命令均在**服务器上解压后的项目根目录**执行，不是在本机私人文献目录执行。

## 3. 配置并启动网站

```sh
cp deploy/.env.example deploy/.env
```

编辑 `deploy/.env`：

```dotenv
SITE_BASE_URL=https://你的实际域名
SITE_REGISTRATION_OPEN=false
SITE_MAX_ACCOUNTS=50
SITE_STORAGE_GB=10
SITE_IMAGE_TAG=local
```

`SITE_BASE_URL` 必须是完整 HTTPS 地址，不含路径或结尾斜线；不要保留 `example.com`。先保持注册关闭，完成运营账户与流程检查后再开放。`SITE_MAX_ACCOUNTS` 是站点账户数量上限，`SITE_STORAGE_GB` 是站点数据存储限额（包括报告）；它们不替代操作系统层面的磁盘监控。

```sh
docker compose --env-file deploy/.env -f deploy/compose.yaml config --quiet
docker compose --env-file deploy/.env -f deploy/compose.yaml up -d --build website
docker compose --env-file deploy/.env -f deploy/compose.yaml ps
```

首次构建需要从镜像仓库及 Python 包源下载依赖。镜像中的 Python、Caddy 使用固定系列标签，标签本身可能更新；正式维护时应保留经过验收的镜像并记录镜像摘要。Python 顶层依赖版本在 `requirements-website.txt` 中声明。

先创建运营账户：

```sh
docker compose --env-file deploy/.env -f deploy/compose.yaml exec website python -m website.manage create-operator operator_name
```

命令会交互式要求密码，不要把密码写进命令行、聊天或配置示例。已有普通账户需要改为运营者时，使用：

```sh
docker compose --env-file deploy/.env -f deploy/compose.yaml exec website python -m website.manage operator existing_username
```

启动 HTTPS 入口：

```sh
docker compose --env-file deploy/.env -f deploy/compose.yaml up -d caddy
docker compose --env-file deploy/.env -f deploy/compose.yaml ps
```

健康检查访问容器自身，同时携带配置域名的 Host 请求头。不要简单用无 Host 的 `localhost` 请求测试生产实例，否则站点的 Host 校验会拒绝请求。

## 4. 开放注册前验收

在受控验收时段临时将注册开关设为 `true` 并重建网站容器，只让两名测试客户注册；完成后可改回 `false`。使用这两名客户和一个运营账户，至少走完一次：

1. 客户 A 注册、上传虚构 Word 与 PDF、创建并提交核验订单。
2. 运营者在订单台看到该订单，接单并进入对应核验工作台。
3. 保存带理由的人工复核，生成并交付报告。
4. 客户 A 在自己账户看到交付结果，下载文件并核对内容。
5. 客户 B 无法查看客户 A 的任务、文件、订单和交付报告。
6. 交付后继续修改工作稿，确认客户已交付版本不会被悄悄替换。
7. 重启网站容器，确认账户、订单和报告仍在。
8. 检查 HTTPS、浏览器 Cookie、实际上传限额，以及手机和桌面浏览器的点击流程。
9. 如启用邮件服务，按 [邮箱配置](EMAIL_SETUP.md) 使用受控邮箱实际测试：绑定、验证码过期／重发、找回密码和修改后所有设备退出。真实邮件收件验收不能用模拟发送器代替。

这些是部署验收步骤，不能把本机接口测试替代为“公网已验收”。不要用原私人论文作为公开示例。

验收后将注册开关设为 `true`，重新创建网站容器使环境变量生效：

```sh
docker compose --env-file deploy/.env -f deploy/compose.yaml up -d website
```

`restart` 不会加载新的环境变量。Compose 环境变量规则见 [Docker 官方说明](https://docs.docker.com/compose/how-tos/environment-variables/variable-interpolation/)。

## 5. 运营与持久化

- `website-data` 卷保存账户、会话、订单、客户文件和交付版本，必须持久化。
- `caddy-data` 和 `caddy-config` 卷保存证书与代理状态。
- 删除或重新创建容器不会主动删除这些卷；**不要执行 `docker compose down -v`**。
- 服务设置了自动重启、日志轮换、容器内存和进程数量限制。它们降低失控影响，但不能替代监控、备份或受隔离的文档处理队列。
- 服务只有一个核验处理队列。超大扫描件、无文字层或异常 PDF 可能需要人工处理，不承诺所有文件自动完成。
- 运营者能访问其核验工作所需的客户资料；运营密码只授予实际处理订单的人。
- 交付的报告只说明核验范围与发现，不代表学校、期刊或第三方认证。

检查服务状态和近期日志：

```sh
docker compose --env-file deploy/.env -f deploy/compose.yaml ps
docker compose --env-file deploy/.env -f deploy/compose.yaml logs --tail 100 website caddy
```

不要把含客户资料的日志或数据库作为公开调试附件。限额接近上限时先处理存储与业务积压，再扩大邀请范围。

## 6. 一致性备份与恢复演练

SQLite 与文件交付需要一起备份。试点阶段最清楚的备份方法是选择无活动核验时段，短暂停止网站，打包**整个** `website-data` 卷，再启动。只复制正在写入的 `.sqlite3` 主文件并不构成完整备份。

以下为 Linux 服务器示例，在项目根目录执行。`backups` 应位于访问受控、空间足够的位置：

```sh
mkdir -p backups
chmod 700 backups
docker compose --env-file deploy/.env -f deploy/compose.yaml stop website
docker compose --env-file deploy/.env -f deploy/compose.yaml run --rm --no-deps --user 0 \
  --entrypoint tar -v "$(pwd)/backups:/backup" website \
  -czf /backup/website-data-YYYYMMDD-HHMM.tar.gz -C /data .
docker compose --env-file deploy/.env -f deploy/compose.yaml start website
```

每次换成不同的实际日期时间文件名，检查打包命令成功后再把备份复制到受控的第二存储位置。无论备份是否成功，都应恢复网站并检查健康状态。备份含全部客户文档与账户数据，不能混入代码部署包或发给客户。

恢复演练应使用**新的 Compose 项目名和全新数据卷**，先保持其 HTTPS 入口不启动。解压备份后验证账户、订单、文档哈希和交付版本，再制定切换计划。不要直接把待验证备份覆盖到正在运行的正式数据卷。恢复演练尚未在本机执行。

## 7. 更新与退回

先停止接收新订单或关闭注册，等当前核验结束，备份数据并保留旧代码包和旧镜像。更新代码后构建新镜像、重建网站容器，按第 4 节复测。

如果新版本出现问题，使用保留的旧镜像启动。若新版本更改了数据库结构，必须先确认旧版本兼容，必要时在新卷恢复升级前备份；不要盲目用旧代码读取新结构。

## 下一阶段仍需补齐

公开接单前要确定服务定价、支付及退款规则、客户支持渠道、资料保存期限和删除处理方式。目前未接入线上付款或订单邮件通知。邮箱验证码与密码找回已实现，但需要配置发件服务并进行实际收信验收；配置为空时功能明确关闭。扩大到任意陌生用户上传之前，还应加入独立文件处理进程、处理超时、告警与实际恢复演练。

以上边界不影响当前小范围人工核验流程试跑，但应写清楚再对外承诺交付周期。
