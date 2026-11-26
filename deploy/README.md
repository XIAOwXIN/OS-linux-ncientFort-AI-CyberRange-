# 阿里云控制面部署

本目录用于将当前模拟对局控制面部署到 Ubuntu 服务器。它不部署 C2 靶机、Docker Runner 或真实 verified 验证器。

## 服务器建议

- Ubuntu 22.04 或更高版本
- 2 vCPU / 4 GiB 内存起步
- 60 GiB 以上系统盘
- 公网只开放 22、80、443
- 8123 仅监听本机，由 Nginx 反向代理

## 部署

将项目放置到 `/opt/yinglei`，进入项目根目录后执行：

```bash
sudo bash deploy/install.sh
```

服务配置在 `/etc/yinglei/yinglei.env`，管理员 Token 由安装脚本首次生成。不要把该文件提交到仓库或发送给 Agent。

## 检查

```bash
sudo systemctl status yinglei
sudo systemctl status nginx
bash deploy/health-check.sh
```

## 备份

```bash
sudo bash deploy/backup-runs.sh
```

建议配置 root 定时任务，每日备份 `/opt/yinglei/runs`，并将 `/var/backups/yinglei` 复制到异地存储。

## 当前边界

- 当前控制面使用 SQLite、JSONL 和本地运行目录。
- 当前服务是模拟对局与 Agent 接入原型。
- C1/C2/C3/C4 代码不会因为本部署脚本自动变成生产 verified 环境。
- 正式 C2 执行节点应与本控制面分离。
