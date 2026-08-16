# راهنمای کامل دیپلوی jobhunt (صفر تا صد)

این نسخه شامل همه‌ی فیکس‌هایی هست که وسط راه لازم شدن — اگه از اول (سرور جدید یا ری‌دیپلوی کامل) شروع می‌کنی، این ترتیب رو دنبال کن تا دوباره به همون مشکلات نخوری.

---

## ۰. پیش‌نیازها

- CentOS Stream 9/10, Rocky, یا Alma (نه CentOS 7 — SQLite قدیمیه)
- دسترسی root یا sudo
```bash
sudo dnf -y install python3.12 python3.12-pip git rsync
timedatectl                                  # چک کن الان چیه
sudo timedatectl set-timezone Asia/Tehran    # تایمر روزانه بر همین timezone حساب می‌کنه
```

---

## ۱. گرفتن سورس

```bash
git clone <repo-url> /srv/python/backend/magento-job-scraper
cd /srv/python/backend/magento-job-scraper
git checkout dev
```

---

## ۲. اجرای نصب‌کننده

```bash
sudo ./scripts/deploy_centos.sh
```

این کار خودش:
- کاربر سیستمی `jobhunt` رو می‌سازه (اگه نباشه)
- کد رو با `rsync` به `/opt/jobhunt` سینک می‌کنه
- `venv` می‌سازه و `pip install -e .` می‌زنه (نصب editable — یعنی وابستگی‌ها فقط از `pyproject.toml` میان، نه `requirements.txt`)
- مالکیت/دسترسی فایل‌ها رو درست می‌کنه، `restorecon` (اگه SELinux فعاله)
- systemd unit ها رو نصب می‌کنه با `ExecStart=.venv/bin/jobhunt run --notify` (فرم درست — نه `python -m jobhunt`، چون اون به `cwd` وابسته‌ست و ممکنه نسخه‌ی اشتباه رو resolve کنه)

⚠️ **نکته‌ی مهم:** `providers.yaml` جزو exclude های rsync نیست (برخلاف `.env`/`data/`/`credentials/`). یعنی هر بار این اسکریپت اجرا بشه، نسخه‌ی `/opt/jobhunt/providers.yaml` با نسخه‌ی سورس عوض می‌شه. پس هر تغییری تو providers.yaml می‌خوای، باید تو **سورس** (`/srv/python/backend/magento-job-scraper/providers.yaml`) بدی و commit کنی، نه فقط رو `/opt/jobhunt`.

---

## ۳. تنظیم Secrets (اولین بار / نصب تازه)

```bash
sudo -u jobhunt vi /opt/jobhunt/.env
```
حداقل این‌ها رو پر کن:
- `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_IDS`
- `GOOGLE_CREDENTIALS_FILE`, `GOOGLE_SPREADSHEET_ID`, `GOOGLE_SHEET_NAME`
- کلیدهای provider های free API (Adzuna, USAJobs, Findwork) در صورت وجود
- `OPENROUTER_API_KEY` اگه LLM classification می‌خوای (اختیاری ولی توصیه‌شده — دقت track تشخیص رو بالا می‌بره)
- کلیدهای provider های third-party که فعال کردی (مثلاً `THEIRSTACK_API_KEY`) — **این کلیدها فقط تو `.env` می‌رن، نه تو `providers.yaml`**

```bash
sudo install -o jobhunt -g jobhunt -m 600 \
     service-account.json /opt/jobhunt/credentials/service-account.json
chmod 600 /opt/jobhunt/.env
```

اگه از یه دیپلوی قبلی دیتابیس داری، `data/jobs.db` رو هم کپی کن — وگرنه اولین اجرا همه‌ی job های فعلی رو "جدید" حساب می‌کنه و یه سیل تلگرام/شیت راه می‌افته.

---

## ۴. فعال‌سازی Provider های اختیاری (اگه لازمه)

تو **سورس** (`/srv/python/backend/magento-job-scraper/providers.yaml`) ویرایش کن:
```yaml
theirstack:
    enabled: true
```
بعد:
```bash
git add providers.yaml && git commit -m "Enable theirstack"
sudo ./scripts/deploy_centos.sh   # دوباره دیپلوی کن تا اعمال بشه
```

---

## ۵. تأیید نصب

```bash
cd /opt/jobhunt && sudo -u jobhunt .venv/bin/python -c "import jobhunt; print(jobhunt.__version__)"
sudo -u jobhunt /opt/jobhunt/.venv/bin/jobhunt doctor
sudo -u jobhunt /opt/jobhunt/.venv/bin/jobhunt providers
```
همه باید سبز/OK باشن. `doctor` این‌ها رو چک می‌کنه: نسخه‌ی Python/SQLite، مسیرهای دیتابیس/output/logs، توکن تلگرام، دسترسی گوگل‌شیت.

---

## ۶. تست دستی قبل از فعال کردن تایمر

```bash
sudo -u jobhunt /opt/jobhunt/.venv/bin/jobhunt run --no-sheet --no-export
```
(بدون side effect — چیزی به شیت append نمی‌شه، فایلی نوشته نمی‌شه). اگه خروجی منطقی بود (منابع OK، تعداد match شده منطقیه)، یه تست کامل بزن:
```bash
sudo systemctl start jobhunt.service
sudo journalctl -u jobhunt -n 40 --no-pager
```
چک کن: همه‌ی منابع `[ok]`، `Sheet: updated`، `Telegram: X sent, 0 failed`.

---

## ۷. فعال کردن اجرای روزانه

```bash
sudo systemctl enable --now jobhunt.timer
systemctl list-timers jobhunt.timer
```
`NEXT` باید ساعت ۱۰:۰۰ به‌وقت Asia/Tehran باشه.

---

## دستورهای پرکاربرد روزمره

```bash
# اجرای کامل دستی
sudo -u jobhunt /opt/jobhunt/.venv/bin/jobhunt run --notify

# اجرای تست بدون side effect
sudo -u jobhunt /opt/jobhunt/.venv/bin/jobhunt run --no-sheet --no-export

# فقط remote/hybrid
sudo -u jobhunt /opt/jobhunt/.venv/bin/jobhunt run --remote remote,hybrid --notify

# محدودیت سن آگهی (روز)
sudo -u jobhunt /opt/jobhunt/.venv/bin/jobhunt run --max-age 60 --notify

# چک محیط / provider ها / آمار
sudo -u jobhunt /opt/jobhunt/.venv/bin/jobhunt doctor
sudo -u jobhunt /opt/jobhunt/.venv/bin/jobhunt providers
sudo -u jobhunt /opt/jobhunt/.venv/bin/jobhunt stats

# لاگ آخرین اجرای systemd
sudo journalctl -u jobhunt -n 40 --no-pager

# وضعیت تایمر
systemctl list-timers jobhunt.timer
```

## آپدیت کد بعداً

```bash
cd /srv/python/backend/magento-job-scraper
git pull                              # یا هر تغییری که خودت دادی
sudo ./scripts/deploy_centos.sh       # idempotent — .env/credentials/data/logs دست‌نخورده می‌مونن
```
سرویس `Type=oneshot` هست، پس نیازی به `systemctl restart` بعد از تغییر `.env` یا کد نیست — اجرای بعدی (تایمر یا دستی) خودش نسخه‌ی تازه رو می‌خونه.

## مشکلاتی که قبلاً پیش اومد (برای مرجع)

| علامت | علت | فیکس |
|---|---|---|
| `ModuleNotFoundError: No module named 'jobhunt'` | اجرا از دایرکتوری اشتباه؛ `python -m jobhunt` به `cwd` وابسته‌ست | همیشه با مسیر کامل `.venv/bin/jobhunt` اجرا کن |
| `ExecStart` رو `python -m jobhunt` نشون می‌ده نه `.venv/bin/jobhunt` | نصب قدیمی‌تر بوده، نه از این نسخه‌ی `deploy_centos.sh` | `sudo ./scripts/deploy_centos.sh` رو دوباره بزن |
| `pyyaml is not installed` تو لاگ | `pyyaml` تو `requirements.txt` بود ولی نه تو `pyproject.toml`، و editable install فقط از `pyproject.toml` می‌خونه | فیکس شده — الان تو `pyproject.toml` هست |
| provider که فعال کرده بودی دوباره `disabled` شد | `providers.yaml` رو مستقیم رو `/opt/jobhunt` عوض کرده بودی، نه رو سورس؛ deploy بعدی overwrite‌ش کرد | همیشه تغییرات providers.yaml رو تو سورس بده و commit کن |