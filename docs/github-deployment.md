# استقرار Kalam Studio با GitHub Actions

## مدل‌های تارس — 0.5.0، ۲۰۲۶-۱۲-۰۴

اتصال متنی Tars در کنار AvalAI با [بیلد، آزمون و استقرار موفق](https://github.com/FarzadKalam/KalamStudio/actions/runs/47355981855) از منبع `d18e0297fab933d0c5a6b08054f6693e24bf07a4` منتشر شد. HTML واقعی و فایل ورودی شامل رابط تارس، و سلامت دروازه با وضعیت `ok` تأیید شدند. کلید تارس در این انتشار تنظیم نشده و آزمون واقعی حساب هنوز باقی است؛ [راهنمای اتصال](tars-text-provider.md) محل تنظیم امن و محدودسازی مدل‌ها را توضیح می‌دهد. پروژهٔ اصلی تازه سیستم در این انتشار تغییری نکرد.

هر push به شاخهٔ `main` ابتدا frontend و backend را build و اعتبارسنجی می‌کند و سپس همان release را با SSH/rsync روی سرور فعال می‌کند. نسخهٔ قبلی در مسیر releaseهای سرور باقی می‌ماند و اسکریپت deploy در صورت خطا rollback می‌کند.

در تنظیمات GitHub repository این Secretها را بسازید:

- `KALAM_STUDIO_SSH_HOST`: آدرس سرور
- `KALAM_STUDIO_SSH_PORT`: پورت SSH؛ مقدار فعلی `2244`
- `KALAM_STUDIO_SSH_USER`: مقدار فعلی `root`
- `KALAM_STUDIO_SSH_KEY`: کلید خصوصی deploy، بدون passphrase یا با agent مناسب

کلید عمومی متناظر باید در `authorized_keys` کاربر deploy روی سرور باشد. فایل‌های `.secrets` و داده‌های runtime عمداً وارد repository نمی‌شوند.

## پل اینستاگرام تازه سیستم — ۲۰۲۶-۱۲-۰۳

رابط 0.4.0 و فایل انتقال با [اجرای موفق انتشار](https://github.com/FarzadKalam/KalamStudio/actions/runs/46979651880) نصب شدند. مجوز محدود سه پیج از سازمان kalamapp در [اجرای تنظیم پل](https://github.com/FarzadKalam/KalamStudio/actions/runs/46988306318) ثبت شد؛ [به‌روزرسانی نهایی انتقال](https://github.com/FarzadKalam/KalamStudio/actions/runs/46989335558) نیز با تأیید سلامت دروازه موفق بود. در بررسی زندهٔ ۲۰۲۶-۱۲-۰۳، پلن BoxAPI فعال و هر سه پیج مجاز فعال بودند؛ ظرفیت ۴ و مصرف ۳ تأیید شد.

برای تغییر کلید محدود، Secret با نام KALAM_TAZE_INSTAGRAM_TOKEN و متغیر KALAM_TAZE_INSTAGRAM_URL در مخزن تنظیم می‌شوند. همان workflow موجود با ورودی configure_instagram_only=true، تنظیم امن و فایل انتقال را با پشتیبان و امکان بازگشت نصب و فقط سرویس gateway را بازراه‌اندازی می‌کند؛ build رابط اجرا نمی‌شود. کلید مرکزی BoxAPI در این مسیر منتقل نمی‌شود. فایل امن /etc/kalam-design/taze-instagram.env را در Git ثبت نکنید.


## رابط اتصال مدیریت‌شده — 0.4.1، ۲۰۲۶-۱۲-۰۳

[بیلد، آزمون و استقرار نسخهٔ 0.4.1](https://github.com/FarzadKalam/KalamStudio/actions/runs/47004295071) موفق بود. توکن محدود از قبل روی سرور ثبت است؛ در حالت managed فرم کلید BoxAPI مخفی و پیوند اتصالات همان دامنهٔ سازمان نمایش داده می‌شود. نشان مبدأ فقط روی پاسخ‌های تازه سیستم دیده می‌شود. منطق پاسخ هوشمند استودیو فعال باقی مانده است.
