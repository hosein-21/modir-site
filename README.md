# modir-site

## پنل تحت وب مدیر

اجرای پنل:

```bash
uvicorn panel:app --host 0.0.0.0 --port $PORT
```

متغیرهای محیطی الزامی:

- `DATABASE_URL`
- `ADMIN_PASSWORD` با حداقل ۸ کاراکتر

متغیرهای اختیاری: `TRIAL_DAYS` و `TZ_NAME` و `PANEL_SECRET`.

## فهرست دستورات BotFather

```text
start - راهنمای شروع
help - راهنمای ربات
panel - لینک پنل مدیریت
status - وضعیت اشتراک
groups - فهرست گروه‌ها
group - مدیریت یک گروه
search - جستجوی گروه
activate - فعال‌سازی اشتراک
renew - تمدید اشتراک
trial - مشاهده یا شروع دوره آزمایشی
cut - قطع اشتراک
stats - آمار کلی
broadcast - ارسال پیام همگانی
queue - مشاهده دستورات در صف
settings - تنظیمات ربات
admins - فهرست مدیران
addadmin - افزودن مدیر
removeadmin - حذف مدیر
badwords - فهرست کلمات محدود
addbadword - افزودن کلمه محدود
delbadword - حذف کلمه محدود
lock - قفل گروه
unlock - رفع قفل گروه
health - وضعیت سرویس
```
