import os
import re
import requests
import asyncio
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import Application, CommandHandler, MessageHandler, CallbackQueryHandler, ContextTypes, filters
import yt_dlp

# ضَع التوكين الخاص بك هنا
BOT_TOKEN = os.getenv("BOT_TOKEN", "8856803618:AAHBrTzQfoJ0j0-K2O4ZLXxkyPD_1L0ioFU")
BOT_ENABLED = os.getenv("BOT_ENABLED", "true").lower() in {"1", "true", "yes", "on"}

# مجلد مؤقت للتحميلات قبل الإرسال
DOWNLOAD_DIR = "./downloads"
os.makedirs(DOWNLOAD_DIR, exist_ok=True)

# دالة التعامل مع روابط منصة Meyon
def get_meyon_info(url: str):
    if "meyon.com.ye" not in url:
        return url, {}

    uuid_match = re.search(r'([a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12})', url)
    if not uuid_match:
        short_id = url.split('/')[-1].split('?')[0]
        api_url = f"https://meyon.com.ye/api/v1/videos/{short_id}"
    else:
        video_uuid = uuid_match.group(1)
        api_url = f"https://meyon.com.ye/api/v1/videos/{video_uuid}"

    meyon_headers = {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/122.0.0.0 Safari/537.36',
        'Referer': 'https://meyon.com.ye/'
    }

    try:
        response = requests.get(api_url, headers=meyon_headers, timeout=15)
        if response.status_code == 200:
            data = response.json()
            target_url = None
            if data.get('streamingPlaylists'):
                target_url = data['streamingPlaylists'][0]['playlistUrl']
            elif data.get('files'):
                target_url = data['files'][0]['fileUrl']
            if target_url:
                return target_url, meyon_headers
    except Exception:
        pass

    return url, meyon_headers

# أمر البدء /start
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "أهلاً بك! 👋\nأرسل لي أي رابط فيديو وسأقوم بتحليله وعرض الجودات المتاحة لك لتحميله."
    )

def get_content_type_label(content_type: str) -> str:
    labels = {
        'video': '🎬 فيديو',
        'playlist': '📚 قائمة تشغيل',
        'channel': '📣 قناة'
    }
    return labels.get(content_type, '🎬 فيديو')


def detect_content_type(url: str) -> str:
    lower_url = url.lower()
    if any(marker in lower_url for marker in ['playlist', '/playlist', '?list=', '&list=', '/pl/']):
        return 'playlist'
    if any(marker in lower_url for marker in ['channel', '/channel/', '/c/', '/user/', '/@']):
        return 'channel'
    return 'video'


async def handle_url(update: Update, context: ContextTypes.DEFAULT_TYPE):
    raw_url = update.message.text.strip()
    status_msg = await update.message.reply_text("اختر نوع الرابط أولاً:")

    keyboard = [
        [InlineKeyboardButton("🎬 فيديو", callback_data="content|video")],
        [InlineKeyboardButton("📚 قائمة تشغيل", callback_data="content|playlist")],
        [InlineKeyboardButton("📣 قناة", callback_data="content|channel")],
    ]

    context.user_data['pending_url'] = raw_url
    context.user_data['detected_content_type'] = detect_content_type(raw_url)

    await status_msg.edit_text(
        "هل هذا الرابط هو:\n- فيديو\n- قائمة تشغيل\n- قناة؟",
        reply_markup=InlineKeyboardMarkup(keyboard)
    )

async def process_video_selection(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    raw_url = context.user_data.get('pending_url')
    if not raw_url:
        await query.edit_message_text("لم يتم العثور على رابط صالح.")
        return

    await query.edit_message_text("جاري تحليل الرابط واستخراج الجودات...")

    target_url, custom_headers = get_meyon_info(raw_url)

    ydl_opts = {
        'nocheckcertificate': True,
        'quiet': True,
        'noplaylist': True,
        'socket_timeout': 30,
        'retries': 10
    }
    if custom_headers:
        ydl_opts['http_headers'] = custom_headers

    try:
        loop = asyncio.get_running_loop()

        def extract():
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                return ydl.extract_info(target_url, download=False)

        info = await loop.run_in_executor(None, extract)
        formats = info.get('formats', [])

        if not formats:
            await query.edit_message_text("لم يتم العثور على صيغ متاحة لهذا الرابط.")
            return

        context.user_data['target_url'] = target_url
        context.user_data['custom_headers'] = custom_headers
        context.user_data['video_title'] = info.get('title', 'فيديو بدون عنوان')
        context.user_data['video_info'] = info

        keyboard = []
        added_qualities = set()

        for fmt in formats:
            fmt_id = fmt.get('format_id')
            vcodec = fmt.get('vcodec', 'none')
            height = fmt.get('height')

            if vcodec != 'none' and height and height not in added_qualities:
                added_qualities.add(height)
                button_text = f"🎬 {height}p"
                keyboard.append([InlineKeyboardButton(button_text, callback_data=f"dl|{fmt_id}|{height}p")])

        keyboard.insert(0, [InlineKeyboardButton("⚡ أعلى جودة مدمجة تلقائياً", callback_data="dl|best|أعلى جودة")])

        reply_markup = InlineKeyboardMarkup(keyboard)
        await query.edit_message_text(
            f"🎥 **{info.get('title', 'الفيديو')}**\n\nاختر الجودة المطلوبة لتنزيل الفيديو:",
            reply_markup=reply_markup,
            parse_mode="Markdown"
        )

    except Exception as e:
        await query.edit_message_text(f"حدث خطأ أثناء تحليل الرابط: {str(e)}")


# معالجة التنزيل مع ضبط المهلة وإعادة المحاولة لتجاوز التايم أوت
async def button_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    data = query.data.split("|")

    if data[0] == "content":
        selected_type = data[1] if len(data) > 1 else context.user_data.get('detected_content_type', 'video')
        selected_label = get_content_type_label(selected_type)

        if selected_type == 'video':
            await process_video_selection(update, context)
            return

        if selected_type == 'playlist':
            await query.edit_message_text(
                f"تم تحديد النوع: {selected_label}\n\nهذا الرابط يخص قائمة تشغيل، ويمكنك إرسال رابط فيديو مباشر إذا كنت ترغب في التحميل مباشرة."
            )
            return

        if selected_type == 'channel':
            await query.edit_message_text(
                f"تم تحديد النوع: {selected_label}\n\nهذا الرابط يخص قناة، ويمكنك إرسال رابط فيديو مباشر إذا كنت ترغب في التحميل مباشرة."
            )
            return

        return

    if data[0] != "dl":
        return

    fmt_id = data[1]
    quality_label = data[2] if len(data) > 2 else "غير محددة"
    
    target_url = context.user_data.get('target_url')
    custom_headers = context.user_data.get('custom_headers')
    video_title = context.user_data.get('video_title', 'فيديو بدون عنوان')
    video_info = context.user_data.get('video_info', {})

    await query.edit_message_text("جاري تنزيل الفيديو وترتيبه... يرجى الانتظار ⏳")

    user_id = query.from_user.id
    output_template = os.path.join(DOWNLOAD_DIR, f"{user_id}_%(title)s.%(ext)s")

    selected_format = 'bv*+ba/b' if fmt_id == 'best' else f"{fmt_id}+ba/{fmt_id}"

    download_opts = {
        'format': selected_format,
        'outtmpl': output_template,
        'nocheckcertificate': True,
        'quiet': True,
        'socket_timeout': 60,
        'retries': 15,
        'fragment_retries': 15,
        'downloader': 'aria2c',
        'downloader_args': {
            'aria2c': ['-x16', '-s16', '-k1M', '--timeout=60', '--connect-timeout=60']
        }
    }
    if custom_headers:
        download_opts['http_headers'] = custom_headers

    downloaded_file = None
    try:
        loop = asyncio.get_running_loop()

        def download():
            with yt_dlp.YoutubeDL(download_opts) as ydl:
                info_dict = ydl.extract_info(target_url, download=True)
                filename = ydl.prepare_filename(info_dict)
                return filename, info_dict

        downloaded_file, info_dict = await loop.run_in_executor(None, download)

        if not os.path.exists(downloaded_file):
            base_name, _ = os.path.splitext(downloaded_file)
            for ext in ['.mp4', '.mkv', '.webm', '.ts']:
                if os.path.exists(base_name + ext):
                    downloaded_file = base_name + ext
                    break

        if os.path.exists(downloaded_file):
            size_bytes = os.path.getsize(downloaded_file)
            file_size_mb = round(size_bytes / (1024 * 1024), 2)

            duration = info_dict.get('duration')
            duration_str = "غير معروف"
            if duration:
                minutes, seconds = divmod(int(duration), 60)
                duration_str = f"{minutes:02d}:{seconds:02d}"

            uploader = video_info.get('uploader') or 'غير معروف'
            channel = video_info.get('channel') or 'غير معروف'
            webpage_url = video_info.get('webpage_url') or target_url
            description = (video_info.get('description') or 'لا توجد تفاصيل إضافية').strip()
            if len(description) > 180:
                description = description[:180] + '...'

            caption_text = (
                f"✅ **تم التحميل بنجاح!**\n\n"
                f"📌 **العنوان:** {video_title}\n"
                f"🎯 **الجودة:** {quality_label}\n"
                f"📦 **الحجم:** {file_size_mb} ميجابايت\n"
                f"⏱️ **المدة:** {duration_str}\n"
                f"👤 **الناشر:** {uploader}\n"
                f"📣 **القناة:** {channel}\n"
                f"🔗 **الرابط:** {webpage_url}\n"
                f"📝 **الوصف:** {description}\n\n"
                f"🤖 بواسطة: @ROH_DownloaderBot"
            )

            await query.edit_message_text("جاري رفع الفيديو إلى تليجرام... 📤")

            with open(downloaded_file, 'rb') as video:
                await context.bot.send_video(
                    chat_id=query.message.chat_id,
                    video=video,
                    caption=caption_text,
                    parse_mode="Markdown",
                    supports_streaming=True
                )
            await query.delete_message()
        else:
            await query.edit_message_text("تعذر العثور على الملف بعد التنزيل.")

    except Exception as e:
        await query.edit_message_text(f"حدث خطأ أثناء التحميل: {str(e)}")

    finally:
        if downloaded_file and os.path.exists(downloaded_file):
            os.remove(downloaded_file)

def main():
    if not BOT_ENABLED:
        print("BOT_DISABLED: تم إيقاف البوت حسب متغير البيئة BOT_ENABLED=false")
        return

    app = Application.builder().token(BOT_TOKEN).build()

    app.add_handler(CommandHandler("start", start))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_url))
    app.add_handler(CallbackQueryHandler(button_callback))

    print("البوت يعمل الآن...")
    app.run_polling()

if __name__ == "__main__":
    if BOT_ENABLED:
        main()
    else:
        print("BOT_DISABLED: البوت غير فعال في هذه النسخة، يتم تشغيل الموقع فقط.")
