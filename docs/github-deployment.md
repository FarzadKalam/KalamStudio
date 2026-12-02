# استقرار Kalam Studio با GitHub Actions

هر push به شاخهٔ `main` ابتدا frontend و backend را build و اعتبارسنجی می‌کند و سپس همان release را با SSH/rsync روی سرور فعال می‌کند. نسخهٔ قبلی در مسیر releaseهای سرور باقی می‌ماند و اسکریپت deploy در صورت خطا rollback می‌کند.

در تنظیمات GitHub repository این Secretها را بسازید:

- `KALAM_STUDIO_SSH_HOST`: آدرس سرور
- `KALAM_STUDIO_SSH_PORT`: پورت SSH؛ مقدار فعلی `2244`
- `KALAM_STUDIO_SSH_USER`: مقدار فعلی `root`
- `KALAM_STUDIO_SSH_KEY`: کلید خصوصی deploy، بدون passphrase یا با agent مناسب

کلید عمومی متناظر باید در `authorized_keys` کاربر deploy روی سرور باشد. فایل‌های `.secrets` و داده‌های runtime عمداً وارد repository نمی‌شوند.

## پل اینستاگرام تازه سیستم — ۲۰۲۶-۱۲-۰۳

رابط 0.4.0 و فایل انتقال با [اجرای موفق انتشار](https://github.com/FarzadKalam/KalamStudio/actions/runs/46979651880) نصب شدند. مجوز محدود سه پیج از سازمان kalamapp در [اجرای تنظیم پل](https://github.com/FarzadKalam/KalamStudio/actions/runs/46988306318) ثبت شد؛ [به‌روزرسانی نهایی انتقال](https://github.com/FarzadKalam/KalamStudio/actions/runs/46989335558) نیز با تأیید سلامت دروازه موفق بود. پلن BoxAPI فعلاً فعال نیست؛ اجرای واقعی پاسخ‌ها پس از تأمین اعتبار باید با پیام واقعی بررسی شود.

برای تغییر کلید محدود، Secret با نام KALAM_TAZE_INSTAGRAM_TOKEN و متغیر KALAM_TAZE_INSTAGRAM_URL در مخزن تنظیم می‌شوند. همان workflow موجود با ورودی configure_instagram_only=true، تنظیم امن و فایل انتقال را با پشتیبان و امکان بازگشت نصب و فقط سرویس gateway را بازراه‌اندازی می‌کند؛ build رابط اجرا نمی‌شود. کلید مرکزی BoxAPI در این مسیر منتقل نمی‌شود. فایل امن /etc/kalam-design/taze-instagram.env را در Git ثبت نکنید.
