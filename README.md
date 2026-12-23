# YouTube 频道更新监测（国内免 VPN）

盯住指定 YouTube 账号，一有新视频就把**标题 + 发布时间**推到国内的企业微信 / 飞书 / 钉钉。
所有出网动作都在服务器上完成，**同事侧不需要任何代理**。

已内置：`@HondaJPPR` → `UC74rufV9sOK7FbiOuGAUfBA`（本田技研工業株式会社官方号）

---

## 一、5 步上线（约 10 分钟）

### 1. 建仓库
在 GitHub 新建一个仓库，把这几个文件传上去：

```
youtube-monitor/
├── youtube_monitor.py
├── channels.json
└── .github/workflows/youtube-monitor.yml
```

> 建议建 **Public** 仓库：Actions 分钟数无限，可以把频率调到 10 分钟一次。
> 如果必须是 **Private**：免费额度 2000 分钟/月，GitHub 按「每次运行最少 1 分钟」计费，
> 所以每 30 分钟一次 ≈ 1440 分钟/月，勉强够；**不要用 15 分钟**（会超）。

### 2. 拿机器人 Webhook

| 渠道 | 位置 | 环境变量名 |
|---|---|---|
| 企业微信 | 群设置 → 群机器人 → 添加 → 复制 Webhook | `WECOM_WEBHOOK` |
| 飞书 | 群设置 → 群机器人 → 自定义机器人 | `FEISHU_WEBHOOK` |
| 钉钉 | 群设置 → 智能群助手 → 自定义 | `DINGTALK_WEBHOOK` |

### 3. 配到仓库 Secrets
仓库 → Settings → Secrets and variables → Actions → New repository secret
把上表对应变量名和 Webhook 地址填进去（只填你要用的那个）。

### 4. 打开 Actions
仓库 → Actions 标签页 → 允许 workflows → 选「YouTube 更新监测」→ Run workflow 手动跑一次。

**第一次运行只建立基线，不推送**（避免把历史 15 条全刷出来）。
看到日志 `→ 首次运行，只建立基线` 就是正常的。之后每有新视频才会推。

### 5. 验证
本地或 Actions 里执行：

```bash
python3 youtube_monitor.py --test
```

能收到「联通测试」消息，说明整条链路通了。

---

## 二、加频道

### 方式 A：只知道 @名称（推荐先这样）
```bash
python3 youtube_monitor.py --resolve 频道handle
```
输出类似 `@xxx -> UCxxxxxxxxxxxxxxxxxxxxxx`，把 ID 填进 `channels.json`。

> `--resolve` 必须能访问 YouTube 才有效，在你本机（国内）会失败，**在 Actions 里跑或让海外同事跑**。

### 方式 B：直接填 handle，脚本每次自己反查
`channels.json` 里只填 `"handle": "@xxx"`、`id` 留空即可。缺点是每次多一次请求，不建议长期这样。

### 配置字段说明
```json
{
  "name": "本田技研工業株式会社 (Honda)",   // 推送里显示的名字，可自己改中文
  "handle": "@HondaJPPR",
  "id": "UC74rufV9sOK7FbiOuGAUfBA",       // 有 ID 时优先用 ID，最稳
  "link_base": "",                         // 填了内部中转站地址，推送链接就指向它
  "enabled": true
}
```

---

## 三、关键设计说明（为什么这么写）

| 设计 | 原因 |
|---|---|
| 用频道 RSS 而不是 Data API | 官方 RSS 零配额、无需 API Key、一次拿最新 15 条；Data API 每天 1 万配额，只做监测是浪费 |
| 首次运行只建基线 | 否则上线瞬间会推 15 条历史视频，客户会以为系统坏了 |
| 状态存 `state.json` 并回写仓库 | 免费、无需数据库；顺便解决「仓库 60 天无提交导致定时任务被 GitHub 自动停用」的坑 |
| 单频道失败不中断 | 一个频道抽风不应该让整次运行标红，日志里能定位到是哪个 |
| 推送链接可改指向 | **YouTube 链接国内点开是打不开的**，等你有内部中转站，把 `link_base` 填上，卡片链接就转到自家页面 |

---

## 四、已知限制（提前告诉你，省得后期踩坑）

1. **延迟不是实时的**：GitHub Actions 的 cron 最小 5 分钟，且高峰期会排队几分钟。实际「发布 → 收到通知」大约 10~40 分钟。如果客户要求 5 分钟内，必须换成常驻 VPS + 1 分钟轮询。
2. **封面图默认不带**：缩略图存在 `i.ytimg.com`，国内同样打不开。要显示封面，需要在服务器上把图下载后转存到你自己的域名（Level 1 一起做）。
3. **RSS 只给最新 15 条**：如果频道一天发超过 15 条（本频道约 3 天 1 条，安全），可能漏。监测频率越低越要注意。
4. **私享/会员限定视频抓不到**：RSS 只覆盖公开视频。
5. **本频道更新节奏**：39.2 万订阅、约 2110 条视频、近 29 天 10 条 ≈ 每 3 天 1 条。所以对这个号来说，**30 分钟一次完全够，甚至 1 小时一次都行**，不用为频率焦虑。

---

## 五、下一步（Level 1，需要一台海外 VPS）

```
轮询 → 发现新视频 → 自动 yt-dlp 下载 1080p → 存盘/对象存储
      → 内部页面列表（可直接播放）→ 推送卡片带「已在库中」标记
```

做到这一步，客户连「点 YouTube 链接」都不需要，这是最省心的终态。
在 `youtube-monitor.py` 的 `dispatch()` 前加一段 subprocess 调 yt-dlp 即可，需要的话我直接给你补上。

> （注：部分内容由豆包 AI 生成）