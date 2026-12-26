# Construct3D Studio 🏗️✨

**تبدیل مدل‌های سه‌بعدی سازه (`.dwg`، `.dxf`، `.glb`، `.gltf`، `.obj`، `.stl`، `.ifc`) به یک فایل HTML تعاملی، سبک و کاملاً آفلاین با WebGL**

Convert 3D structural & architectural CAD/BIM models (`.dwg`, `.dxf`, `.glb`, `.gltf`, `.obj`, `.stl`, `.ifc`) into a **single self-contained, offline WebGL HTML viewer** optimized for both desktop and mobile browsers (including Telegram/WhatsApp in-app browsers).

---

## امکانات کلیدی (Features)

- **رابط کاربری مدرن با Drag & Drop (`app.py` / `app_ui.html`)**: فایل سه‌بعدی را بکشید و رها کنید، پیشرفت لحظه‌ای را ببینید، پیش‌نمایش سه‌بعدی بگیرید و فایل HTML را دانلود کنید.
- **خروجی تک‌فایل و کاملاً آفلاین (`template.html`)**: بدون نیاز به اینترنت یا CDN؛ مش‌ها با کوانتیزه‌سازی `Int16` و Base64 فشرده می‌شوند.
- **طراحی واکنش‌گرا برای موبایل و دسکتاپ**:
  - رندر استودیویی PBR + تم **روز / شب** (`تم شب`) + نمایش خطوط لبه تیز CAD
  - نوار ابزار ۵ ستونه منظم در موبایل، کارت معرفی جمع‌شونده در بالا، کادربندی هوشمند دوربین در حالت عمودی گوشی
  - پنل **لایه‌های سازه** با کادر جستجو و دکمه نمایش/مخفی کردن همه
  - ابزار **اطلاعات المان** با هایلایت قطعه و زوم نزدیک
- **تنظیمات برندینگ و لوگو از داخل UI**: ایمپورت لوگوی دایره‌ای، نام، سمت، خدمات، شماره تماس و کارت همکار — به همراه **تیک حذف کامل لوگو و مشخصات** برای خروجی خام.
- **پشتیبانی مستقیم از `.dwg` بدون نیاز به اتوکد**: با استفاده از LibreDWG (`dwg2dxf.exe`) که توسط `setup.bat` به‌صورت خودکار دریافت می‌شود.
- **ساخت فایل اجرایی مستقل `.exe`**: قابلیت بسته‌بندی در یک تک‌فایل `Construct3D_Studio.exe` با PyInstaller برای اجرا روی سیستم‌های بدون Python.

---

## شروع سریع (Quick Start — Windows)

1. نصب **Python 3.12** از [python.org](https://www.python.org/downloads/) *(در صفحه اول نصب تیک **Add python.exe to PATH** را بزنید)*.
2. کلون کردن مخزن و اجرای یک‌باره `setup.bat`:
   ```bash
   git clone <YOUR_GITHUB_REPO_URL>
   cd construct3d
   setup.bat
   ```
   > `setup.bat` به‌صورت خودکار محیط مجازی `.venv` را می‌سازد، کتابخانه‌های `ezdxf`، `numpy` و `trimesh` را نصب می‌کند، `config.json` را از روی `config.example.json` می‌سازد و `LibreDWG` را برای پشتیبانی از `.dwg` دانلود می‌کند.
3. اجرای رابط کاربری:
   - روی **`run_ui.bat`** دابل‌کلیک کنید (مرورگر خودکار روی `http://127.0.0.1:8088` باز می‌شود).

---

## استفاده از خط فرمان (CLI)

```powershell
.\.venv\Scripts\python.exe .\build_3d_html.py "path\to\model.dwg" -o "output\model.html"
```

گزینه‌های پرکاربرد:
- `--title "عنوان دلخواه"` : تغییر عنوان صفحه HTML
- `--no-brand` : تولید خروجی خام بدون لوگو و کارت معرفی
- `--part-info` : ذخیره شناسه و ابعاد هر قطعه برای ابزار «اطلاعات المان»
- `--raw-colors` : حفظ رنگ‌های خام CAD بدون نرم‌سازی استودیویی
- `--edge-angle 28` : زاویه تشخیص خطوط لبه تیز (بر حسب درجه)
- `--scale 0.001` : تعیین دستی ضریب واحد به متر (در حالت عادی خودکار تشخیص داده می‌شود)

*(همچنین می‌توانید هر فایل سه‌بعدی را بکشید و مستقیم روی **`convert.bat`** رها کنید.)*

---

## ساخت فایل اجرایی مستقل (`.exe`) برای ارسال به دیگران

اگر می‌خواهید فایل اجرایی مستقل بسازید تا دیگران بدون نصب Python از آن استفاده کنند:
```powershell
.\.venv\Scripts\pip.exe install pyinstaller
.\build_exe.bat
```
فایل نهایی در `dist/Construct3D_Studio.exe` ساخته می‌شود *(می‌توانید این فایل را در بخش **GitHub Releases** منتشر کنید)*.

---

## ساختار پروژه (Project Structure)

| فایل / پوشه | توضیح |
| --- | --- |
| `app.py` | سرور محلی سبک (بدون فریم‌ورک اضافه، فقط کتابخانه استاندارد پایتون) |
| `app_ui.html` | رابط کاربری وب مدرن با Drag & Drop و مدیریت لوگو/تنظیمات |
| `build_3d_html.py` | موتور تبدیل فایل‌های `.dwg/.dxf/.glb/.obj/.stl/.ifc` به HTML |
| `template.html` | قالب نمایشگر سه‌بعدی WebGL (واکنش‌گرا برای موبایل و دسکتاپ) |
| `config.example.json` | نمونه فایل تنظیمات (فایل شخصی `config.json` در `.gitignore` قرار دارد) |
| `setup.bat` / `run_ui.bat` / `convert.bat` | اسکریپت‌های نصب، اجرا و تبدیل سریع در ویندوز |
| `Construct3D_Studio.spec` / `build_exe.bat` | پیکربندی ساخت فایل اجرایی تک‌فایل با PyInstaller |

---

## مجوز (License)
این پروژه تحت مجوز [MIT](LICENSE) منتشر شده است.
