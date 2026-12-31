#!/usr/bin/env python3
"""Send A/B edition launch status notifications after every daily/recovery run.

Always posts a concise status report to a pinned GitHub Issue ('雷达新闻上线日报（自动推送）')
when GH_TOKEN and GITHUB_REPOSITORY are available (triggers GitHub email + GitHub Mobile App
push notifications with zero extra secrets). Also forwards to optional phone/WeChat channels
when configured as repository secrets:
  - SERVERCHAN_SENDKEY (WeChat ServerChan)
  - PUSHPLUS_TOKEN     (WeChat PushPlus)
  - BARK_URL           (iOS Bark, e.g. https://api.day.app/<key>)
  - TELEGRAM_BOT_TOKEN + TELEGRAM_CHAT_ID
  - NTFY_TOPIC         (ntfy.sh topic name or full URL)
"""
import argparse
import json
import os
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BJ = timezone(timedelta(hours=8))
ISSUE_TITLE = "雷达新闻上线日报（自动推送）"
SITE_URL = "https://franklee24.github.io/Rader-News/"


def _read_json(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return {}


def _count_events(data):
    return sum(
        c.get("count", 0)
        for t in (data.get("tiers") or {}).values()
        for c in (t or {}).values()
    )


def build_report(source_label="", run_url=""):
    now_bj = datetime.now(BJ).strftime("%Y-%m-%d %H:%M")
    handoff = _read_json(ROOT / "data" / "ai_review" / "handoff_latest.json")
    target = str(handoff.get("generated_beijing") or now_bj)
    a = _read_json(ROOT / "data" / "daily.json")
    b = _read_json(ROOT / "data" / "b_daily.json")

    def line(label, data, expected_status):
        gen = str(data.get("generated_beijing") or "无")
        ed = data.get("ai_editorial") or {}
        st = str(ed.get("status") or "unknown")
        cand = ed.get("candidate_count") or 0
        scr = ed.get("screened_count") or 0
        ev = _count_events(data)
        ai_n = len(data.get("ai_news") or [])
        ok = gen >= target and st == expected_status
        icon = "✅ 成功" if ok else ("⏳ 待更新" if gen < target else "⚠️ 异常")
        return ok, f"- **{label}**：{icon}｜期次 `{gen}`｜状态 `{st}`｜处理 `{scr}/{cand}`｜展示 `{ev}` 条（AI `{ai_n}` 条）"

    a_ok, a_line = line("A 版（纯 AI）", a, "active")
    b_ok, b_line = line("B 版（人工 AI）", b, "manual_gemini_web_review")

    if a_ok and b_ok:
        title = f"✅ 雷达新闻 {target} 双版已上线"
    elif a_ok or b_ok:
        done = "A版" if a_ok else "B版"
        miss = "B版" if a_ok else "A版"
        title = f"⏳ 雷达新闻 {target}：{done}已上线，{miss}待完成/补发中"
    else:
        title = f"⚠️ 雷达新闻 {target} 双版尚未上线"

    lines = [
        f"### {title}",
        "",
        a_line,
        b_line,
        "",
        f"- **推送时间（北京）**：`{now_bj}`",
        f"- **目标期次**：`{target}`",
    ]
    if source_label:
        lines.append(f"- **触发任务**：{source_label}")
    if run_url:
        lines.append(f"- **运行详情**：{run_url}")
    lines.extend([
        f"- **在线查看**：[纯AI版]({SITE_URL}) ｜ [人工AI版]({SITE_URL}?edition=B)",
    ])
    body = "\n".join(lines)
    plain = f"{title}\nA版: {'成功' if a_ok else '未完成'} ({a.get('generated_beijing')})\nB版: {'成功' if b_ok else '未完成'} ({b.get('generated_beijing')})\n{SITE_URL}"
    return title, body, plain, (a_ok and b_ok)


def _http_json(url, method="GET", body=None, headers=None, timeout=15):
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def post_github_issue(title, body):
    token = os.getenv("GH_TOKEN") or os.getenv("GITHUB_TOKEN")
    repo = os.getenv("GITHUB_REPOSITORY")
    if not token or not repo:
        print("NOTIFY_SKIP github_issue: missing GH_TOKEN or GITHUB_REPOSITORY")
        return False
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "User-Agent": "Radar-News-Notifier/1.0",
        "Content-Type": "application/json",
    }
    base = f"https://api.github.com/repos/{repo}/issues"
    try:
        issues = _http_json(f"{base}?state=open&per_page=30", headers=headers)
        target = next((it for it in issues if it.get("title") == ISSUE_TITLE), None)
        if not target:
            target = _http_json(
                base,
                method="POST",
                headers=headers,
                body={
                    "title": ISSUE_TITLE,
                    "body": "本 Issue 由 GitHub Actions 自动维护，每天早晚（北京时间 06:00 / 17:00）推送 A/B 双版上线结果。开启 GitHub 邮件或 App 通知即可实时收到推送。",
                },
            )
        num = target["number"]
        _http_json(
            f"{base}/{num}/comments",
            method="POST",
            headers=headers,
            body={"body": body},
        )
        print(f"NOTIFY_OK github_issue=#{num}")
        return True
    except Exception as exc:
        print(f"NOTIFY_ERR github_issue: {exc}")
        return False


def post_optional_channels(title, body, plain):
    sent = []

    sendkey = os.getenv("SERVERCHAN_SENDKEY", "").strip()
    if sendkey:
        try:
            data = urllib.parse.urlencode({"title": title, "desp": body}).encode("utf-8")
            req = urllib.request.Request(f"https://sctapi.ftqq.com/{sendkey}.send", data=data, method="POST")
            urllib.request.urlopen(req, timeout=15).read()
            sent.append("serverchan")
        except Exception as exc:
            print(f"NOTIFY_ERR serverchan: {exc}")

    pushplus = os.getenv("PUSHPLUS_TOKEN", "").strip()
    if pushplus:
        try:
            _http_json(
                "https://www.pushplus.plus/send",
                method="POST",
                headers={"Content-Type": "application/json"},
                body={"token": pushplus, "title": title, "content": body, "template": "markdown"},
            )
            sent.append("pushplus")
        except Exception as exc:
            print(f"NOTIFY_ERR pushplus: {exc}")

    bark = os.getenv("BARK_URL", "").strip().rstrip("/")
    if bark:
        try:
            url = f"{bark}/{urllib.parse.quote(title)}/{urllib.parse.quote(plain)}?url={urllib.parse.quote(SITE_URL)}"
            urllib.request.urlopen(url, timeout=15).read()
            sent.append("bark")
        except Exception as exc:
            print(f"NOTIFY_ERR bark: {exc}")

    tg_token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    tg_chat = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if tg_token and tg_chat:
        try:
            _http_json(
                f"https://api.telegram.org/bot{tg_token}/sendMessage",
                method="POST",
                headers={"Content-Type": "application/json"},
                body={"chat_id": tg_chat, "text": plain, "disable_web_page_preview": False},
            )
            sent.append("telegram")
        except Exception as exc:
            print(f"NOTIFY_ERR telegram: {exc}")

    ntfy = os.getenv("NTFY_TOPIC", "").strip()
    if ntfy:
        try:
            url = ntfy if ntfy.startswith("http") else f"https://ntfy.sh/{ntfy}"
            req = urllib.request.Request(
                url,
                data=plain.encode("utf-8"),
                headers={"Title": title.encode("ascii", "ignore").decode() or "Radar-News", "Click": SITE_URL},
                method="POST",
            )
            urllib.request.urlopen(req, timeout=15).read()
            sent.append("ntfy")
        except Exception as exc:
            print(f"NOTIFY_ERR ntfy: {exc}")

    if sent:
        print("NOTIFY_OK channels=" + ",".join(sent))
    return sent


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", default="")
    ap.add_argument("--run-url", default="")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    title, body, plain, both_ok = build_report(args.source, args.run_url)
    print(title)
    print(body)
    if args.dry_run:
        return
    post_github_issue(title, body)
    post_optional_channels(title, body, plain)


if __name__ == "__main__":
    main()
