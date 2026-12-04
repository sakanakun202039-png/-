import os
import time
from datetime import datetime, timezone, timedelta
import requests

HANDLE = os.environ["BSKY_HANDLE"]
APP_PASSWORD = os.environ["BSKY_APP_PASSWORD"]
WEBHOOK_URL = os.environ["DISCORD_WEBHOOK_URL"]
TARGET_ACTOR = "489wiki.bsky.social"
LAST_SEEN_FILE = "last_seen.txt"


def parse_iso(ts_str):
    if not ts_str:
        return None
    try:
        return datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
    except ValueError:
        return None


def get_item_time(item):
    # リポストの場合はリポストした時刻、通常投稿はインデックス時刻を優先
    reason = item.get("reason")
    if reason and reason.get("indexedAt"):
        return reason["indexedAt"]
    return item["post"].get("indexedAt") or item["post"]["record"].get("createdAt", "")


def load_last_seen():
    if not os.path.exists(LAST_SEEN_FILE):
        return "", ""
    with open(LAST_SEEN_FILE, "r", encoding="utf-8") as f:
        content = f.read().strip()
    if "|" in content:
        uri, ts = content.split("|", 1)
        return uri.strip(), ts.strip()
    return content, ""


def save_last_seen(uri, ts):
    # 未来すぎるタイムスタンプが記録されるのを防止（現在時刻+5分まで）
    now_limit = datetime.now(timezone.utc) + timedelta(minutes=5)
    dt = parse_iso(ts)
    if dt and dt > now_limit:
        ts = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    with open(LAST_SEEN_FILE, "w", encoding="utf-8") as f:
        f.write(f"{uri}|{ts}\n")


def send_discord(payload):
    for _ in range(3):
        res = requests.post(WEBHOOK_URL, json=payload, timeout=15)
        if res.status_code == 429:
            retry_after = res.json().get("retry_after", 2)
            time.sleep(float(retry_after) + 0.5)
            continue
        res.raise_for_status()
        return


def main():
    # 1. Blueskyログイン
    session_res = requests.post(
        "https://bsky.social/xrpc/com.atproto.server.createSession",
        json={"identifier": HANDLE, "password": APP_PASSWORD},
        timeout=15,
    )
    session_res.raise_for_status()
    access_jwt = session_res.json()["accessJwt"]

    # 2. 最新フィード取得
    feed_res = requests.get(
        "https://bsky.social/xrpc/app.bsky.feed.getAuthorFeed",
        headers={"Authorization": f"Bearer {access_jwt}"},
        params={"actor": TARGET_ACTOR, "limit": 20},
        timeout=15,
    )
    feed_res.raise_for_status()
    feed = feed_res.json().get("feed", [])
    if not feed:
        return

    last_uri, last_ts = load_last_seen()
    new_items = []

    if not last_uri:
        # 初回実行時は最新1件のみ
        new_items = [feed[0]]
    else:
        # まずID（URI）で一致を探す
        found_index = None
        for idx, item in enumerate(feed):
            if item["post"]["uri"] == last_uri:
                found_index = idx
                break

        if found_index is not None:
            new_items = feed[:found_index]
        elif last_ts:
            # IDが消されていた場合：タイムスタンプ比較で新しいものだけ抽出
            last_dt = parse_iso(last_ts)
            if last_dt:
                for item in feed:
                    item_dt = parse_iso(get_item_time(item))
                    if item_dt and item_dt > last_dt:
                        new_items.append(item)
            else:
                new_items = [feed[0]]
        else:
            # 旧形式のlast_seen.txtでIDが消えていた場合
            new_items = [feed[0]]

    if not new_items:
        return

    # 古い順（投稿順）に並べ替えて送信
    for item in reversed(new_items):
        post = item["post"]
        record = post.get("record", {})
        author = post.get("author", {})
        text = record.get("text", "")
        uri = post["uri"]
        rkey = uri.split("/")[-1]
        handle = author.get("handle", TARGET_ACTOR)
        display_name = author.get("displayName") or handle
        post_url = f"https://bsky.app/profile/{handle}/post/{rkey}"

        is_repost = bool(item.get("reason"))
        title = (
            f"🔁 {display_name} (@{handle}) のリポスト"
            if is_repost
            else f"{display_name} (@{handle})"
        )

        # 画像抽出
        images = []
        embed = post.get("embed", {})
        if embed.get("$type") == "app.bsky.embed.images#view":
            images = [img["fullsize"] for img in embed.get("images", [])]
        elif embed.get("$type") == "app.bsky.embed.recordWithMedia#view":
            media = embed.get("media", {})
            if media.get("$type") == "app.bsky.embed.images#view":
                images = [img["fullsize"] for img in media.get("images", [])]

        main_embed = {
            "title": title,
            "url": post_url,
            "description": text if text else "（テキストなし）",
            "color": 0x1185FE,
        }
        if images:
            main_embed["image"] = {"url": images[0]}

        embeds = [main_embed]
        for extra_img in images[1:4]:
            embeds.append({"url": post_url, "image": {"url": extra_img}})

        send_discord({"embeds": embeds})
        time.sleep(1.5)

    # 最新アイテムのURIとタイムスタンプを保存
    newest = new_items[0]
    save_last_seen(newest["post"]["uri"], get_item_time(newest))


if __name__ == "__main__":
    main()
