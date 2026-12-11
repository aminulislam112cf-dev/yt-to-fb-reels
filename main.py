import os
import sys
import requests
import yt_dlp
from google import genai

# এনভায়রনমেন্ট ভেরিয়েবল (GitHub Secrets থেকে আসবে)
YT_CHANNEL_URL = os.environ.get("YT_CHANNEL_URL", "").strip()
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
FB_PAGE_ID = os.environ.get("FB_PAGE_ID", "").strip()
FB_ACCESS_TOKEN = os.environ.get("FB_PAGE_ACCESS_TOKEN", "").strip()

HISTORY_FILE = "uploaded_videos.txt"
COOKIES_FILE = "cookies.txt"
VIDEO_FILE = "short_video.mp4"
FB_API_VERSION = "v24.0"


def get_uploaded_ids():
    if not os.path.exists(HISTORY_FILE):
        return set()
    with open(HISTORY_FILE, "r", encoding="utf-8") as f:
        return {line.strip() for line in f if line.strip() and not line.startswith("#")}


def save_uploaded_id(video_id):
    with open(HISTORY_FILE, "a", encoding="utf-8") as f:
        f.write(f"{video_id}\n")


def get_shorts_url(url):
    # লিংকের শেষে ?si=... থাকলে তা বাদ দিয়ে পরিষ্কার /shorts লিংক তৈরি করবে
    url = url.split("?")[0].rstrip("/")
    if not url.endswith("/shorts"):
        url += "/shorts"
    return url


def fetch_next_short(channel_url, uploaded_ids):
    ydl_opts = {
        "extract_flat": True,
        "playlistend": 25,  # সর্বশেষ ২৫টি শর্টস চেক করবে
        "remote_components": ["ejs:github"],
        "quiet": True,
    }
    if os.path.exists(COOKIES_FILE) and os.path.getsize(COOKIES_FILE) > 0:
        ydl_opts["cookiefile"] = COOKIES_FILE

    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(get_shorts_url(channel_url), download=False)
        entries = info.get("entries", [])

    for entry in entries:
        vid_id = entry.get("id")
        if vid_id and vid_id not in uploaded_ids:
            return vid_id
    return None


def download_short(video_id):
    video_url = f"https://www.youtube.com/shorts/{video_id}"
    ydl_opts = {
        # Facebook Reels-এর জন্য H.264 MP4 + AAC অডিও সবচেয়ে ভালো
        "format": "bestvideo[ext=mp4][vcodec^=avc1]+bestaudio[ext=m4a]/bestvideo[ext=mp4]+bestaudio/best[ext=mp4]/best",
        "outtmpl": VIDEO_FILE,
        "merge_output_format": "mp4",
        "remote_components": ["ejs:github"],
        "quiet": False,
    }
    if os.path.exists(COOKIES_FILE) and os.path.getsize(COOKIES_FILE) > 0:
        ydl_opts["cookiefile"] = COOKIES_FILE

    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(video_url, download=False)
        duration = info.get("duration") or 0

        # Facebook Reels API-তে ভিডিওর দৈর্ঘ্য ৩ থেকে ৯০ সেকেন্ডের মধ্যে হতে হয়
        if duration < 3 or duration > 90:
            print(f"ভিডিও {video_id}-এর দৈর্ঘ্য {duration} সেকেন্ড (Reels লিমিট: ৩-৯০ সেকেন্ড)। স্কিপ করা হচ্ছে।")
            return None

        ydl.download([video_url])
        return {
            "title": info.get("title", ""),
            "description": (info.get("description") or "")[:500],
        }


def generate_caption(title, description):
    if not GEMINI_API_KEY:
        return title

    prompt = (
        "তুমি একজন দক্ষ সোশ্যাল মিডিয়া কনটেন্ট ক্রিয়েটর। নিচের ইউটিউব শর্ট ভিডিওর টাইটেল ও বিবরণ দেখে "
        "ফেসবুক রিলস (Facebook Reels)-এর জন্য একটি আকর্ষণীয়, সংক্ষিপ্ত এবং এনগেজিং ক্যাপশন বাংলায় লিখে দাও। "
        "শেষে ৩-৫টি প্রাসঙ্গিক হ্যাশট্যাগ দেবে। কোনো ভূমিকা বা অতিরিক্ত ব্যাখ্যা লিখবে না, শুধু ক্যাপশনটি দেবে।\n\n"
        f"টাইটেল: {title}\n"
        f"বিবরণ: {description}"
    )

    try:
        client = genai.Client(api_key=GEMINI_API_KEY)
        response = client.models.generate_content(
            model="gemini-3.5-flash-lite",
            contents=prompt,
        )
        text = (response.text or "").strip()
        return text if text else title
    except Exception as e:
        print(f"Gemini API এরর (টাইটেল ব্যবহার করা হবে): {e}")
        return title


def upload_to_facebook_reels(video_path, caption):
    base_url = f"https://graph.facebook.com/{FB_API_VERSION}/{FB_PAGE_ID}/video_reels"

    # ধাপ ১: আপলোড সেশন শুরু করা
    start_resp = requests.post(
        base_url,
        data={"upload_phase": "start", "access_token": FB_ACCESS_TOKEN},
        timeout=30,
    )
    start_data = start_resp.json()
    if "video_id" not in start_data or "upload_url" not in start_data:
        raise RuntimeError(f"FB Start Upload ব্যর্থ: {start_data}")

    fb_video_id = start_data["video_id"]
    upload_url = start_data["upload_url"]
    file_size = os.path.getsize(video_path)
    print(f"FB সেশন শুরু হয়েছে। Video ID: {fb_video_id}, Size: {file_size} bytes")

    # ধাপ ২: ভিডিও ফাইল আপলোড করা
    with open(video_path, "rb") as video_file:
        upload_resp = requests.post(
            upload_url,
            headers={
                "Authorization": f"OAuth {FB_ACCESS_TOKEN}",
                "offset": "0",
                "file_size": str(file_size),
                "Content-Type": "application/octet-stream",
            },
            data=video_file,
            timeout=300,
        )
    if upload_resp.status_code != 200:
        raise RuntimeError(f"FB File Upload ব্যর্থ: {upload_resp.text}")
    print("ভিডিও আপলোড সম্পন্ন হয়েছে।")

    # ধাপ ৩: Reel পাবলিশ করা
    finish_resp = requests.post(
        base_url,
        data={
            "access_token": FB_ACCESS_TOKEN,
            "video_id": fb_video_id,
            "upload_phase": "finish",
            "video_state": "PUBLISHED",
            "description": caption,
        },
        timeout=60,
    )
    finish_data = finish_resp.json()
    if not finish_data.get("success", False):
        raise RuntimeError(f"FB Publish ব্যর্থ: {finish_data}")

    print(f"সফলভাবে Facebook Reel পাবলিশ হয়েছে! Response: {finish_data}")


def main():
    if not all([YT_CHANNEL_URL, GEMINI_API_KEY, FB_PAGE_ID, FB_ACCESS_TOKEN]):
        print("প্রয়োজনীয় সব Environment Variables/Secrets সেট করা হয়নি!")
        sys.exit(1)

    uploaded_ids = get_uploaded_ids()
    vid_id = fetch_next_short(YT_CHANNEL_URL, uploaded_ids)

    if not vid_id:
        print("আপলোড করার মতো নতুন কোনো শর্ট ভিডিও পাওয়া যায়নি।")
        return

    print(f"নতুন শর্ট পাওয়া গেছে: {vid_id}")
    meta = download_short(vid_id)

    if meta is None:
        # ৩-৯০ সেকেন্ডের বাইরে হলে হিস্ট্রিতে সেভ করে স্কিপ করবে যাতে আটকে না থাকে
        save_uploaded_id(vid_id)
        return

    caption = generate_caption(meta["title"], meta["description"])
    print(f"জেনারেট করা ক্যাপশন:\n{caption}\n")

    upload_to_facebook_reels(VIDEO_FILE, caption)
    save_uploaded_id(vid_id)

    if os.path.exists(VIDEO_FILE):
        os.remove(VIDEO_FILE)


if __name__ == "__main__":
    main()
