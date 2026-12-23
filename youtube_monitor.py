#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
YouTube 频道更新监测（国内免 VPN 版）

原理：
    脚本跑在「能访问 YouTube 的机器」上（GitHub Actions 的 runner / 海外 VPS），
    只读频道官方 RSS（零 API Key、零配额），对比历史状态找出新视频，
    再通过企业微信 / 飞书 / 钉钉机器人把「标题 + 时间」推给国内同事。
    国内侧不需要任何代理，因为所有出网动作都发生在服务器上。

用法：
    python3 youtube_monitor.py                    # 正常运行（首次只建基线，不推送）
    python3 youtube_monitor.py --dry-run          # 只打印，不推送、不写状态
    python3 youtube_monitor.py --test             # 发一条测试消息，验证机器人通路
    python3 youtube_monitor.py --resolve HondaJPPR  # 由 @handle 反查频道 ID
    python3 youtube_monitor.py --notify-baseline  # 首次运行也把当前最新几条推出来
"""

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone, timedelta

# ---------- 基础配置 ----------

CST = timezone(timedelta(hours=8))
ROOT = os.path.dirname(os.path.abspath(__file__))
CHANNELS_FILE = os.path.join(ROOT, "channels.json")
STATE_FILE = os.path.join(ROOT, "state.json")

RSS_URL = "https://www.youtube.com/feeds/videos.xml?channel_id={cid}"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")
KEEP_IDS = 300          # 每个频道最多记住多少个已见视频 ID
TIMEOUT = 20
RETRY = 3

NS = {
    "atom": "http://www.w3.org/2005/Atom",
    "yt": "http://www.youtube.com/xml/schemas/2015",
    "media": "http://search.yahoo.com/mrss/",
}


# ---------- 工具函数 ----------

def log(msg):
    print(f"[{datetime.now(CST):%H:%M:%S}] {msg}", flush=True)


def http_get(url, timeout=TIMEOUT):
    """带重试的 GET，返回文本。"""
    last = None
    for i in range(RETRY):
        try:
            req = urllib.request.Request(url, headers={
                "User-Agent": UA,
                "Accept-Language": "ja,en;q=0.8,zh-CN;q=0.6",
            })
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read().decode("utf-8", errors="replace")
        except Exception as e:          # noqa: BLE001
            last = e
            if i < RETRY - 1:
                time.sleep(2 * (i + 1))
    raise RuntimeError(f"请求失败 {url} -> {last}")


def load_json(path, default):
    if not os.path.exists(path):
        return default
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:                   # noqa: BLE001
        return default


def save_json(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def parse_time(s):
    """RFC3339 -> 北京时间字符串。"""
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return dt.astimezone(CST).strftime("%Y-%m-%d %H:%M")
    except Exception:                   # noqa: BLE001
        return s or ""


# ---------- 抓取 ----------

def fetch_channel_feed(cid):
    """读频道 RSS，返回最新视频列表（新 -> 旧）。"""
    import xml.etree.ElementTree as ET
    xml_text = http_get(RSS_URL.format(cid=cid))
    root = ET.fromstring(xml_text)

    channel_title = ""
    ct = root.find("atom:title", NS)
    if ct is not None and ct.text:
        channel_title = ct.text.strip()

    videos = []
    for entry in root.findall("atom:entry", NS):
        vid_el = entry.find("yt:videoId", NS)
        title_el = entry.find("atom:title", NS)
        pub_el = entry.find("atom:published", NS)
        thumb_el = entry.find("media:group/media:thumbnail", NS)
        views_el = entry.find("media:group/media:community/media:statistics", NS)
        if vid_el is None:
            continue
        vid = vid_el.text.strip()
        watch_url = f"https://www.youtube.com/watch?v={vid}"
        videos.append({
            "id": vid,
            "title": (title_el.text or "").strip() if title_el is not None else "",
            "published_raw": pub_el.text if pub_el is not None else "",
            "published": parse_time(pub_el.text if pub_el is not None else ""),
            "url": watch_url,
            "link": watch_url,
            "thumb": thumb_el.get("url") if thumb_el is not None else "",
            "views": views_el.get("views") if views_el is not None else "",
        })
    return channel_title, videos


def resolve_handle(handle):
    """由 @handle 或 user/名称 反查 channel_id（必须在能访问 YouTube 的机器上跑）。"""
    handle = handle.lstrip("@")
    for url in (f"https://www.youtube.com/@{handle}",
                f"https://www.youtube.com/user/{handle}",
                f"https://www.youtube.com/c/{handle}"):
        try:
            html = http_get(url)
        except Exception as e:          # noqa: BLE001
            log(f"  {url} 失败：{e}")
            continue
        for pat in (r'"channelId":"(UC[\w-]{22})"', r'"externalId":"(UC[\w-]{22})"'):
            m = re.search(pat, html)
            if m:
                return m.group(1), url
    return None, None


# ---------- 推送 ----------

def build_lines(channel_name, items):
    lines = [f"**{channel_name}** 有新视频（{len(items)} 条）"]
    for v in items:
        title = v["title"] or "（无标题）"
        lines.append(f"- [{title}]({v['link']})｜{v['published']}")
    return "\n".join(lines)


def push_wecom(webhook, text, markdown=True):
    payload = {"msgtype": "markdown", "markdown": {"content": text}} if markdown \
        else {"msgtype": "text", "text": {"content": re.sub(r"[*\[\]\(\)]", "", text)}}
    _post(webhook, payload)


def push_feishu(webhook, text):
    """飞书用 post 富文本，避免 markdown 表格不生效。"""
    payload = {
        "msg_type": "post",
        "content": {"post": {"zh_cn": {"title": "", "content": [
            [{"tag": "text", "text": text}]
        ]}}},
    }
    _post(webhook, payload)


def push_dingtalk(webhook, text):
    _post(webhook, {"msgtype": "markdown", "markdown": {"title": "YouTube 更新", "text": text}})


def push_generic(webhook, text):
    """自定义中转（如内部服务）：直接 POST 纯文本字段。"""
    _post(webhook, {"text": text})


def _post(url, payload):
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers={
        "Content-Type": "application/json", "User-Agent": UA})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        body = r.read().decode("utf-8", errors="replace")
    log(f"  推送返回：{body[:160]}")


def dispatch(text, dry_run=False):
    if dry_run:
        log("  [dry-run] 不真正推送，内容如下：")
        print("-" * 56)
        print(text)
        print("-" * 56)
        return

    targets = [
        ("WECOM_WEBHOOK", push_wecom),
        ("FEISHU_WEBHOOK", push_feishu),
        ("DINGTALK_WEBHOOK", push_dingtalk),
        ("GENERIC_WEBHOOK", push_generic),
    ]
    sent = 0
    for env_name, fn in targets:
        hook = os.environ.get(env_name, "").strip()
        if not hook:
            continue
        try:
            fn(hook, text)
            sent += 1
        except Exception as e:          # noqa: BLE001
            log(f"  ! {env_name} 推送失败：{e}")
    if sent == 0:
        log("  ! 没有配置任何 webhook（WECOM_WEBHOOK / FEISHU_WEBHOOK / DINGTALK_WEBHOOK），仅打印：")
        print("-" * 56)
        print(text)
        print("-" * 56)


# ---------- 主流程 ----------

def main():
    ap = argparse.ArgumentParser(description="YouTube 频道更新监测")
    ap.add_argument("--dry-run", action="store_true", help="只打印不推送、不写状态")
    ap.add_argument("--test", action="store_true", help="发一条测试消息")
    ap.add_argument("--resolve", metavar="HANDLE", help="由 @handle 反查 channel_id")
    ap.add_argument("--notify-baseline", action="store_true", help="首次运行也推送当前最新视频")
    args = ap.parse_args()

    # 反查模式
    if args.resolve:
        cid, src = resolve_handle(args.resolve)
        if cid:
            print(f"@\u200b{args.resolve.lstrip('@')}  ->  {cid}   (来源 {src})")
            print(f"RSS: {RSS_URL.format(cid=cid)}")
            return 0
        print("未能解析，可能是网络不通或该 handle 不存在")
        return 1

    # 测试推送
    if args.test:
        dispatch(f"**YouTube 监测联通测试**\n- 时间：{datetime.now(CST):%Y-%m-%d %H:%M}\n"
                 f"- 如果你看到这条，说明机器人通路已经打通。", args.dry_run)
        return 0

    channels = load_json(CHANNELS_FILE, {"channels": []}).get("channels", [])
    if not channels:
        log(f"! {CHANNELS_FILE} 里没有频道，请先配置 channels")
        return 1

    state = load_json(STATE_FILE, {})
    first_run = not os.path.exists(STATE_FILE)
    total_new = 0
    errors = 0

    for ch in channels:
        cid = (ch.get("id") or "").strip()
        name_cfg = (ch.get("name") or "").strip()
        enabled = ch.get("enabled", True)
        if not enabled:
            log(f"跳过（已禁用）：{name_cfg or cid}")
            continue

        # 支持只填 handle，运行时反查（首次之后建议把 id 固定下来）
        if not cid and ch.get("handle"):
            log(f"反查 {ch['handle']} 的频道 ID ...")
            cid, _ = resolve_handle(ch["handle"])
            if not cid:
                log(f"! {ch['handle']} 反查失败")
                errors += 1
                continue

        try:
            feed_title, videos = fetch_channel_feed(cid)
        except Exception as e:          # noqa: BLE001
            log(f"! 抓取失败 {cid}：{e}")
            errors += 1
            continue

        name = name_cfg or feed_title or cid
        seen = state.get(cid, [])
        seen_set = set(seen)
        new_items = [v for v in videos if v["id"] not in seen_set]

        log(f"{name}：最新 {len(videos)} 条，其中新的 {len(new_items)} 条")

        if first_run and not args.notify_baseline:
            log("  → 首次运行，只建立基线，不推送")
        elif new_items:
            # 新 -> 旧 排列，推送时按时间正序更自然
            new_items_sorted = list(reversed(new_items))
            link_base = (ch.get("link_base") or os.environ.get("LINK_BASE") or "").rstrip("/")
            for v in new_items_sorted:
                # 有内部中转站时，把链接指向自己的页面，客户点开才打得开
                v["link"] = f"{link_base}/?v={v['id']}" if link_base else v["url"]
            dispatch(build_lines(name, new_items_sorted), args.dry_run)
            total_new += len(new_items)

        # 记录状态
        merged = list(dict.fromkeys([v["id"] for v in videos] + seen))[:KEEP_IDS]
        state[cid] = merged
        state.setdefault("_meta", {}).setdefault("names", {})[cid] = name

    if not args.dry_run:
        save_json(STATE_FILE, state)

    log(f"完成：新增 {total_new} 条，失败频道 {errors} 个")
    # 有失败也不算致命，避免 Actions 因单频道抽风整体标红
    return 0


if __name__ == "__main__":
    sys.exit(main())
#（注：内容由AI生成）
