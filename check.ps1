<#
==============================================================================
الصورة الكبيرة في سطر واحد:
ملف `check.ps1` ده هو "بوابة التفتيش والأمان قبل النشر" (Shift-Left Quality &
Security Gate) بتاعة مشروع Nahdi RAG كله — قبل ما تبني حاويات Docker أو تعمل
`git push` على GitHub، السكريبت ده بيعدّي على المشروع كله في 6 مراحل بالترتيب:
1) فحص ترميز UTF-8 (بدون BOM) + سلامة بناء بايثون + تحويل أي `SyntaxWarning`
   لخطأ فوري (عشان يلقط أخطاء زي `\` جوه الـ docstring اللي بتكسر بايثون الجديد).
2) فحص Ruff للأخطاء القاتلة ومشاكل `asyncio` وثغرات الأمان (SAST) على هدف Python 3.11
   مع استثناءات منظمة لملفات `tests/` علشان `assert` وبيانات الاختبار متعملش إنذار كاذب.
3) فحص تسريب الأسرار (DevSecOps): يتأكد إن `.env` وملفات المفاتيح مش متتبّعة في Git،
   ويدور على مفاتيح Groq / OpenAI / GitHub / Google / AWS / Meta / Private Keys في الكود و`docker-compose.yml`.
4) فحص الأنواع الساكن (`mypy`) على `app/` عشان أي تعارض بين Schemas والراوترات يتلقط فوراً.
5) فحص جاهزية Docker و`docker-compose.yml` وملفات `Dockerfile` و`.dockerignore`
   (مع إمكانية تخطيه محلياً قبل الـ push بـ `-SkipDocker` لو Docker Desktop مقفول).
6) تشغيل اختبارات `pytest` (مع خيار `-Coverage` لعرض تقرير السطور اللي لسه متجربتش).

إزاي الملف ده مربوط بباقي المشروع؟
- بيفحص مجلدات `app/` و`streamlit_app/` و`scripts/` و`tests/` و`docker/` و`docker-compose.yml`.
- بيتنادى يدوياً قبل أي `git push` (أو تلقائياً من `run_all.ps1`)، ولو مرّرت `-Up`
  بيشغّل `docker compose up -d --build` مباشرة بس لو الـ 6 مراحل كلها نجحت 100%.
==============================================================================
#>  # وصف معماري وأمني شامل لدور السكريبت في المشروع بالكامل

param(  # تعريف معاملات التشغيل للتحكم في وضع البوابة حسب احتياجك
    [switch]$Fix,  # تفعيل الإصلاح التلقائي لمشاكل Ruff البسيطة (.\check.ps1 -Fix)
    [switch]$Strict,  # وضع بروداكشن صارم: يفشل عند غياب أي أداة ويفعّل كل قواعد Ruff وmypy الصارمة وإجبار Docker
    [switch]$Fast,  # وضع سريع يتخطى mypy وpytest لفحص فوري للـ Syntax والأمان في ثوانٍ
    [switch]$SkipDocker,  # تخطي فحص Docker لما يكون Docker Desktop مقفول وعايز تفحص الكود قبل git push (يُتجاهل مع -Strict أو -Up)
    [switch]$Coverage,  # تفعيل تقرير تغطية السطور (pytest-cov) لكشف أي سطر في app/ لسه متختبرش
    [switch]$Up  # تشغيل docker compose تلقائياً لو الـ 6 مراحل نجحوا بنسبة 100%
)  # نهاية تعريف المعاملات

Set-StrictMode -Version Latest  # تفعيل الوضع الصارم في PowerShell لكشف أي متغير غير معرّف داخل السكريبت نفسه
$ErrorActionPreference = "Continue"  # منع توقف PowerShell 5.1 الكاذب بسبب stderr مع فحص LASTEXITCODE يدوياً بعد كل أمر
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8  # توحيد ترميز المخرجات لـ UTF-8 لعرض العربي والرموز صح في الطرفية

$ProjectRoot = if ($PSScriptRoot) { $PSScriptRoot } else { (Get-Location).Path }  # تحديد المسار الجذري للمشروع سواء شُغّل مباشرة أو من مجلد آخر
Push-Location $ProjectRoot  # الانتقال لمجلد المشروع لضمان صحة كل المسارات النسبية أثناء الفحص

$TargetDirs = @(@("app", "streamlit_app", "scripts", "tests") | Where-Object { Test-Path $_ })  # تغليف المجلدات بـ @() لضمان بقائها مصفوفة دائماً
$Stopwatch = [System.Diagnostics.Stopwatch]::StartNew()  # مؤقت عالي الدقة لحساب الزمن الكلي لكل مراحل البوابة
$Results = New-Object System.Collections.Generic.List[object]  # قائمة منظمة لحفظ نتيجة وزمن كل مرحلة للجدول النهائي
$HasFailure = $false  # مؤشر عام يتقلب True لو فشلت أي بوابة حرجة فيوقف النشر أو البناء
$HasDevProfile = (Test-Path "docker-compose.yml") -and (Select-String -Path "docker-compose.yml" -Pattern "profiles:\s*\[.*dev.*\]" -Quiet)  # كشف وجود dev profile تلقائياً

function Add-Result {  # دالة مساعدة لتسجيل نتيجة كل مرحلة بنفس الشكل الموحد في الجدول النهائي
    param(  # معاملات نتيجة المرحلة
        [string]$Stage,  # اسم المرحلة
        [string]$Status,  # الحالة النهائية (PASS / WARN / SKIP / FAIL)
        [double]$Seconds,  # الزمن المستغرق بالثواني
        [string]$Detail  # ملخص مختصر للنتيجة
    )  # نهاية المعاملات
    $Results.Add([PSCustomObject]@{  # إضافة صف منظم لقائمة النتائج
        Stage   = $Stage  # اسم المرحلة
        Status  = $Status  # الحالة
        TimeSec = [math]::Round($Seconds, 2)  # تقريب الزمن لرقمين عشريين
        Detail  = $Detail  # التفاصيل
    })  # نهاية الإضافة
}  # نهاية دالة Add-Result

function Test-Tool {  # دالة سريعة تتحقق هل أمر معين موجود في PATH (أو جوه البيئة الافتراضية المفعّلة)
    param([string]$Name)  # اسم الأمر المطلوب فحصه
    return $null -ne (Get-Command $Name -ErrorAction SilentlyContinue)  # ترجع True لو الأمر متاح
}  # نهاية دالة Test-Tool

function Test-PythonModule {  # دالة دقيقة تفحص هل مكتبة بايثون مثبتة فعلاً قبل تشغيلها عبر python -m
    param([string]$ModuleName)  # اسم الموديول (مثل mypy أو pytest أو pytest_cov)
    if (-not (Test-Tool "python")) { return $false }  # لو python نفسه مش موجود نرجّع False فوراً
    & python -c "import importlib.util, sys; sys.exit(0 if importlib.util.find_spec('$ModuleName') else 1)" 2>$null | Out-Null  # فحص وجود الموديول بدون استيراده فعلياً
    return ($LASTEXITCODE -eq 0)  # ترجع True لو الموديول مثبت
}  # نهاية دالة Test-PythonModule

function Invoke-Ruff {  # دالة تشغيل Ruff بترتيب ذكي (محلي -> python -m -> uvx) مع عزل المخرجات عن كود الخروج
    param([string[]]$RuffArgs)  # قائمة المعاملات الممررة إلى Ruff
    if (Test-Tool "ruff") {  # الأولوية لنسخة ruff المثبتة محلياً لأنها فورية
        & ruff @RuffArgs | Out-Host  # طباعة النتائج للشاشة مباشرة علشان متختلطش برقم الخروج الراجع
        return [int]$LASTEXITCODE  # إرجاع كود الخروج الصافي (0 عند النجاح)
    }  # نهاية حالة ruff المحلي
    if (Test-PythonModule "ruff") {  # بديل تاني لو ruff مثبتة داخل البيئة ومش ظاهرة كأمر مستقل
        & python -m ruff @RuffArgs | Out-Host  # تشغيلها كموديول وطباعة المخرجات للشاشة
        return [int]$LASTEXITCODE  # إرجاع كود الخروج الصافي
    }  # نهاية حالة python -m ruff
    if (Test-Tool "uvx") {  # بديل تالت: تشغيل ruff معزولاً عبر Astral uvx
        & uvx ruff @RuffArgs | Out-Host  # طباعة النتائج للشاشة بدون تلويث الـ Pipeline
        return [int]$LASTEXITCODE  # إرجاع كود الخروج الصافي
    }  # نهاية حالة uvx
    return -1  # إرجاع -1 معناها الأداة مش متوفرة حالياً
}  # نهاية دالة Invoke-Ruff

try {  # كتلة محمية بـ finally علشان نرجّعك لنفس المجلد الأصلي مهما حصل
    Write-Host ""  # سطر فارغ لترتيب الشكل
    Write-Host "=== Nahdi RAG Production Pre-Flight Gate (Target: Python 3.11 / Docker) ===" -ForegroundColor Cyan  # عنوان البوابة

    # --- المرحلة 1: فحص ترميز UTF-8 وسلامة بناء بايثون + تحويل SyntaxWarning لخطأ فوري ---
    $t = [System.Diagnostics.Stopwatch]::StartNew()  # تشغيل مؤقت المرحلة الأولى
    Write-Host "[1/6] Checking UTF-8 encoding, Python syntax & SyntaxWarnings..." -ForegroundColor Cyan  # إعلان بدء المرحلة الأولى
    $badEncoding = New-Object System.Collections.Generic.List[string]  # قائمة لحفظ أي ملف بترميز معطوب أو UTF-8 BOM
    $utf8Strict = New-Object System.Text.UTF8Encoding($false, $true)  # مفسّر UTF-8 صارم يرمي خطأ عند أي بايت تالف
    foreach ($dir in $TargetDirs) {  # المرور على كل مجلدات الكود المستهدفة
        $pyFiles = @(Get-ChildItem -Path $dir -Recurse -Filter "*.py" -File -ErrorAction SilentlyContinue | Where-Object { $_.FullName -notmatch "\\__pycache__\\" })  # تجاهل __pycache__ وتغليف بـ @() لأمان PS 5.1
        foreach ($pf in $pyFiles) {  # فحص كل ملف بايثون على حدة
            try {  # محاولة فك ترميز الملف بـ UTF-8 الصارم
                $raw = [System.IO.File]::ReadAllBytes($pf.FullName)  # قراءة بايتات الملف الخام
                [void]$utf8Strict.GetString($raw)  # التحقق من سلامة كل حرف عربي أو رمز في الملف
                if ($raw.Length -ge 3 -and $raw[0] -eq 0xEF -and $raw[1] -eq 0xBB -and $raw[2] -eq 0xBF) {  # كشف وجود UTF-8 BOM اللي بيربك أدوات Linux وDocker
                    $badEncoding.Add("$($pf.FullName) (UTF-8 BOM detected)")  # تسجيل تحذير الـ BOM
                }  # نهاية فحص BOM
            } catch {  # لو الملف محفوظ بترميز Windows-1256 أو غير UTF-8
                $badEncoding.Add("$($pf.FullName) (Invalid UTF-8)")  # تسجيل الملف التالف
            }  # نهاية التقاط خطأ الترميز
        }  # نهاية حلقة الملفات
    }  # نهاية حلقة المجلدات

    $compileExit = 0  # تهيئة كود خروج الفحص التركيبي
    if (-not (Test-Tool "python")) {  # التأكد من وجود python قبل محاولة تشغيل compileall
        $badEncoding.Add("python executable not found in PATH (activate .nahdi venv first)")  # رسالة توجيهية واضحة
        $compileExit = 1  # فشل المرحلة
    } elseif ($TargetDirs.Count -gt 0) {  # التأكد من وجود مجلدات كود للفحص
        & python -W error::SyntaxWarning -m compileall -q @TargetDirs  # فحص SyntaxError وIndentationError وتحويل أي SyntaxWarning (زي \`) لخطأ فوري
        $compileExit = $LASTEXITCODE  # حفظ كود خروج الفحص التركيبي
    }  # نهاية فحص compileall
    $t.Stop()  # إيقاف مؤقت المرحلة
    if ($compileExit -ne 0 -or $badEncoding.Count -gt 0) {  # التحقق من نجاح الترميز والـ Syntax والـ SyntaxWarning معاً
        foreach ($be in $badEncoding) { Write-Host "  ERROR: $be" -ForegroundColor Red }  # طباعة الملفات المخالفة بالأحمر
        Add-Result "1. Syntax & UTF-8" "FAIL" $t.Elapsed.TotalSeconds "Syntax, warning, or encoding error"  # تسجيل فشل المرحلة
        $HasFailure = $true  # تفعيل مؤشر الفشل لإيقاف البناء
    } else {  # لو كل الملفات سليمة 100%
        Add-Result "1. Syntax & UTF-8" "PASS" $t.Elapsed.TotalSeconds "All .py files valid UTF-8 & zero warnings"  # تسجيل النجاح
    }  # نهاية تقييم المرحلة الأولى

    # --- المرحلة 2: فحص الأخطاء القاتلة ومشاكل Async وثغرات SAST عبر Ruff (هدف Python 3.11) ---
    $t = [System.Diagnostics.Stopwatch]::StartNew()  # مؤقت المرحلة الثانية
    Write-Host "[2/6] Running Ruff (py311 fatal bugs, FastAPI async & SAST security)..." -ForegroundColor Cyan  # إعلان بدء فحص Ruff
    $ruffRules = if ($Strict) { "E9,F63,F7,F82,B,ASYNC,S" } else { "E9,F63,F7,F82,ASYNC,S105,S106,S107,S307,S608" }  # قواعد قاتلة وأمنية (حقن SQL، eval، أسرار، async)
    $ruffCmdArgs = @("check") + $TargetDirs + @(  # تجميع معاملات Ruff لهدف Python 3.11 المطابق لحاوية Docker
        "--target-version", "py311",  # مطابقة قواعد الفحص لإصدار Python 3.11 داخل Docker
        "--select", $ruffRules,  # تفعيل مجموعة القواعد المختارة
        "--per-file-ignores", "tests/**:S101,tests/**:S105,tests/**:S106"  # السماح بـ assert وبيانات الاختبار الوهمية داخل tests/ بدون إنذار كاذب
    )  # نهاية قائمة معاملات Ruff
    if ($Fix) { $ruffCmdArgs += "--fix" }  # إضافة الإصلاح التلقائي عند تمرير -Fix
    $ruffExit = Invoke-Ruff -RuffArgs $ruffCmdArgs  # تشغيل Ruff عبر الدالة الموحدة
    $t.Stop()  # إيقاف المؤقت
    if ($ruffExit -eq -1) {  # لو Ruff مش متوفر
        $statusRuff = if ($Strict) { $HasFailure = $true; "FAIL" } else { "SKIP" }  # فشل في الصارم أو تخطي مرن في العادي
        Write-Host "  INFO: Install 'ruff' for instant py311 bug & security checks (python -m pip install ruff)" -ForegroundColor Yellow  # أمر التثبيت
        Add-Result "2. Ruff (py311+SAST)" $statusRuff $t.Elapsed.TotalSeconds "ruff/uvx not installed"  # تسجيل الحالة
    } elseif ($ruffExit -ne 0) {  # لو لقى أخطاء قاتلة أو ثغرات أمنية
        Add-Result "2. Ruff (py311+SAST)" "FAIL" $t.Elapsed.TotalSeconds "Fatal bugs or security issues found"  # تسجيل الفشل
        $HasFailure = $true  # منع تشغيل Docker قبل الإصلاح
    } else {  # لو الكود نظيف تماماً
        Add-Result "2. Ruff (py311+SAST)" "PASS" $t.Elapsed.TotalSeconds "Clean against py311 + security rules"  # تسجيل النجاح
    }  # نهاية المرحلة الثانية

    # --- المرحلة 3: فحص تسريب المفاتيح السرية ونظافة Git (DevSecOps Secret Gate) ---
    $t = [System.Diagnostics.Stopwatch]::StartNew()  # مؤقت المرحلة الثالثة
    Write-Host "[3/6] Scanning for leaked API keys & .env git tracking..." -ForegroundColor Cyan  # إعلان بدء الفحص الأمني للأسرار
    $secretHits = New-Object System.Collections.Generic.List[string]  # قائمة لتسجيل أي تسريب أو ملف سري متتبع
    if ((Test-Tool "git") -and (Test-Path ".git")) {  # فحص تتبع الملفات السرية في Git قبل أي push
        foreach ($sensitiveFile in @(".env", ".env.local", ".env.prod", ".env.production")) {  # التحقق إن ولا ملف بيئة سري متتبع في Git
            & git ls-files --error-unmatch $sensitiveFile 2>$null | Out-Null  # فحص هل الملف داخل فهرس Git
            if ($LASTEXITCODE -eq 0) {  # لو متتبع فدي ثغرة تسريب حرجة
                $secretHits.Add("CRITICAL: '$sensitiveFile' is tracked in Git! Run: git rm --cached $sensitiveFile")  # تنبيه فوري مع أمر الإصلاح
            }  # نهاية فحص الملف الحساس
        }  # نهاية حلقة ملفات .env
        $trackedKeys = @(& git ls-files "*.pem" "*.key" "*.p12" "*.pfx" 2>$null)  # كشف أي شهادة أو مفتاح خاص متتبع في Git
        foreach ($tk in $trackedKeys) {  # المرور على أي مفتاح خاص متتبع
            if ($tk) { $secretHits.Add("CRITICAL: Private key file '$tk' is tracked in Git!") }  # تسجيل تنبيه حرج
        }  # نهاية فحص المفاتيح الخاصة
    }  # نهاية فحص Git

    $secretPatterns = @(  # أنماط Regex دقيقة لأشهر المفاتيح السرية بدون إنذارات كاذبة
        @{ Name = "Groq API Key"; Pattern = "gsk_[A-Za-z0-9]{20,}" },  # كشف مفتاح Groq المسرب
        @{ Name = "OpenAI Key"; Pattern = "sk-[A-Za-z0-9]{20,}" },  # كشف مفتاح OpenAI المسرب
        @{ Name = "GitHub Token"; Pattern = "gh[pousr]_[A-Za-z0-9]{20,}" },  # كشف توكن GitHub المسرب
        @{ Name = "Google API Key"; Pattern = "AIza[0-9A-Za-z\-_]{35}" },  # كشف مفتاح Google المسرب
        @{ Name = "AWS Access Key"; Pattern = "AKIA[0-9A-Z]{16}" },  # كشف مفتاح AWS المسرب
        @{ Name = "Meta Access Token"; Pattern = "EAA[A-Za-z0-9]{40,}" },  # كشف توكن Meta WhatsApp Cloud API المسرب
        @{ Name = "Private Key Block"; Pattern = "-----BEGIN (RSA |EC |OPENSSH )?PRIVATE KEY-----" }  # كشف المفاتيح الخاصة
    )  # نهاية مصفوفة أنماط الأسرار
    $binarySkipExts = @(".pyc", ".pyo", ".png", ".jpg", ".jpeg", ".webp", ".gif", ".pdf", ".docx", ".zip", ".whl")  # استثناء الملفات الثنائية لتسريع الفحص
    $scanFiles = New-Object System.Collections.Generic.List[string]  # قائمة موحدة بكل الملفات النصية المطلوب فحصها
    $scanDirs = @($TargetDirs) + @(if (Test-Path "docker") { "docker" })  # تجميع مجلدات الكود وDocker كمصفوفة دائماً
    foreach ($dir in $scanDirs) {  # جمع الملفات النصية من كل مجلد
        $dirFiles = @(Get-ChildItem -Path $dir -Recurse -File -ErrorAction SilentlyContinue | Where-Object {  # فلترة الملفات الثنائية ومجلد الكاش
            ($_.FullName -notmatch "\\__pycache__\\") -and ($binarySkipExts -notcontains $_.Extension.ToLowerInvariant())  # استثناء الكاش والباينري
        })  # نهاية الفلترة
        foreach ($df in $dirFiles) { $scanFiles.Add($df.FullName) }  # إضافة المسار لقائمة الفحص
    }  # نهاية جمع ملفات المجلدات
    foreach ($rootCfg in @("docker-compose.yml", "docker-compose.yaml", ".env.example")) {  # فحص ملفات الإعداد الجذرية أيضاً ضد أي سر منسي
        if (Test-Path $rootCfg) { $scanFiles.Add((Resolve-Path $rootCfg).Path) }  # إضافة الملف الجذري لو موجود
    }  # نهاية جمع الملفات الجذرية

    foreach ($cfPath in $scanFiles) {  # فحص كل ملف نصي ضد جميع أنماط الأسرار
        foreach ($sp in $secretPatterns) {  # اختبار كل نمط مفتاح سري
            $matchesFound = @(Select-String -Path $cfPath -Pattern $sp.Pattern -CaseSensitive -ErrorAction SilentlyContinue)  # بحث حساس لحالة الأحرف لتقليل الإنذارات الكاذبة
            if ($matchesFound.Count -gt 0) {  # لو لقى مفتاح حقيقي داخل الكود
                $secretHits.Add("LEAK [$($sp.Name)] in ${cfPath}:$($matchesFound[0].LineNumber)")  # تسجيل المسار ورقم السطر فقط بدون طباعة السر نفسه
            }  # نهاية تسجيل التسريب
        }  # نهاية حلقة الأنماط
    }  # نهاية حلقة الملفات
    $t.Stop()  # إيقاف المؤقت
    if ($secretHits.Count -gt 0) {  # لو اكتشفنا أي تسريب أو ملف سري متتبع
        foreach ($sh in $secretHits) { Write-Host "  $sh" -ForegroundColor Red }  # طباعة التحذيرات بالأحمر
        Add-Result "3. Secret Scan" "FAIL" $t.Elapsed.TotalSeconds "$($secretHits.Count) secret/git issue(s)"  # تسجيل فشل الفحص الأمني
        $HasFailure = $true  # إيقاف العملية فوراً لحماية المفاتيح
    } else {  # لو المستودع نظيف تماماً
        Add-Result "3. Secret Scan" "PASS" $t.Elapsed.TotalSeconds "No hardcoded keys; .env & git safe"  # تسجيل النجاح
    }  # نهاية المرحلة الثالثة

    # --- المرحلة 4: فحص الأنواع الساكنة (Static Type Check via mypy) ---
    $t = [System.Diagnostics.Stopwatch]::StartNew()  # مؤقت المرحلة الرابعة
    if ($Fast) {  # تخطي فحص الأنواع في الوضع السريع -Fast
        $t.Stop()  # إيقاف المؤقت
        Add-Result "4. Type Check" "SKIP" $t.Elapsed.TotalSeconds "Skipped (-Fast mode)"  # تسجيل التخطي
    } elseif ((Test-Tool "mypy") -or (Test-PythonModule "mypy")) {  # تشغيل mypy سواء كأمر مباشر أو عبر python -m
        Write-Host "[4/6] Running static type check (mypy on app/)..." -ForegroundColor Cyan  # إعلان بدء فحص الأنواع
        $localPyVer = ([string](& python -c "import sys; print(sys.version_info.major, sys.version_info.minor, sep=chr(46))")).Trim()  # قراءة إصدار بايثون المحلي بدقة
        $mypyArgs = @("app", "--python-version", $localPyVer, "--ignore-missing-imports", "--follow-imports=silent", "--no-error-summary")  # إعدادات mypy الأساسية
        if ($Strict) { $mypyArgs += @("--warn-unused-ignores", "--check-untyped-defs") }  # تشديد إضافي في الوضع الصارم -Strict
        if (Test-Tool "mypy") {  # استخدام الأمر المباشر لو متاح
            & mypy @mypyArgs  # تشغيل فحص الأنواع على app/
        } else {  # أو عبر مفسر بايثون النشط
            & python -m mypy @mypyArgs  # تشغيل mypy كموديول
        }  # نهاية اختيار طريقة التشغيل
        $mypyExit = $LASTEXITCODE  # حفظ نتيجة الفحص
        $t.Stop()  # إيقاف المؤقت
        if ($mypyExit -ne 0) {  # أي تعارض أنواع في app/ يفشل البوابة لضمان جودة البروداكشن
            Add-Result "4. Type Check" "FAIL" $t.Elapsed.TotalSeconds "Type mismatches detected"  # تسجيل الفشل
            $HasFailure = $true  # إيقاف النشر حتى تصحيح تعارض الأنواع
        } else {  # لو صفر أخطاء أنواع
            Add-Result "4. Type Check" "PASS" $t.Elapsed.TotalSeconds "Zero mypy errors"  # تسجيل النجاح
        }  # نهاية التقييم
    } else {  # لو mypy مش مثبت
        $t.Stop()  # إيقاف المؤقت
        $statusMypy = if ($Strict) { $HasFailure = $true; "FAIL" } else { "SKIP" }  # فشل في الصارم أو تخطي في العادي
        Add-Result "4. Type Check" $statusMypy $t.Elapsed.TotalSeconds "mypy not installed (optional)"  # تسجيل الحالة
    }  # نهاية المرحلة الرابعة

    # --- المرحلة 5: التحقق من جاهزية Docker وصحة docker-compose.yml وDockerfiles و.dockerignore ---
    $t = [System.Diagnostics.Stopwatch]::StartNew()  # مؤقت المرحلة الخامسة
    if ($SkipDocker -and -not $Strict -and -not $Up) {  # السماح بتخطي Docker محلياً قبل git push لو المستخدم طلب -SkipDocker صراحةً
        $t.Stop()  # إيقاف المؤقت
        Add-Result "5. Docker & Compose" "SKIP" $t.Elapsed.TotalSeconds "Skipped (-SkipDocker mode)"  # تسجيل التخطي بوضوح
    } else {  # تنفيذ الفحص الكامل لطبقة الحاويات
        if ($SkipDocker -and ($Strict -or $Up)) {  # تنبيه لو المستخدم مرّر -SkipDocker مع -Strict أو -Up
            Write-Host "  INFO: -SkipDocker ignored because -Strict or -Up requires Docker validation." -ForegroundColor Yellow  # توضيح السبب
        }  # نهاية التنبيه
        Write-Host "[5/6] Validating Docker daemon, Compose, Dockerfiles & .dockerignore..." -ForegroundColor Cyan  # إعلان بدء فحص الحاويات
        $dockerErrors = New-Object System.Collections.Generic.List[string]  # قائمة أخطاء طبقة الحاويات
        if (-not (Test-Tool "docker")) {  # التأكد من تثبيت Docker CLI
            $dockerErrors.Add("docker CLI not found in PATH")  # تسجيل غياب Docker
        } else {  # فحص المحرك والملفات
            & docker info 2>$null | Out-Null  # فحص هل Docker Desktop شغال فعلياً في الخلفية
            if ($LASTEXITCODE -ne 0) {  # لو مقفول ندي رسالة واضحة ونقترح -SkipDocker للفحص المحلي فقط
                $dockerErrors.Add("Docker Engine is not running (start Docker Desktop, or use -SkipDocker for code-only checks)")  # رسالة توجيهية واضحة
            }  # نهاية فحص المحرك
            & docker compose config -q  # التحقق من صحة بناء docker-compose.yml لوضع الإنتاج الأساسي
            if ($LASTEXITCODE -ne 0) { $dockerErrors.Add("docker-compose.yml invalid in prod profile") }  # تسجيل خطأ ملف الإنتاج
            if ($HasDevProfile) {  # فحص dev profile فقط لو متعرف في docker-compose.yml
                & docker compose --profile dev config -q  # التحقق من صحة docker-compose.yml مع خدمة ngrok
                if ($LASTEXITCODE -ne 0) { $dockerErrors.Add("docker-compose.yml invalid in dev profile") }  # تسجيل خطأ dev profile
            }  # نهاية فحص dev profile
            foreach ($df in @("docker/Dockerfile.api", "docker/Dockerfile.streamlit")) {  # التأكد من وجود ملفات البناء الأساسية
                if (-not (Test-Path $df)) { $dockerErrors.Add("Missing Dockerfile: $df") }  # تسجيل غياب أي Dockerfile
                elseif (Test-Tool "hadolint") {  # تشغيل hadolint تلقائياً لفحص أمان الـ Dockerfile لو مثبتة
                    & hadolint --failure-threshold error $df  # فحص أفضل ممارسات الأمان في الـ Dockerfile
                    if ($LASTEXITCODE -ne 0) { $dockerErrors.Add("hadolint error in $df") }  # تسجيل خطأ hadolint
                }  # نهاية فحص hadolint
            }  # نهاية حلقة Dockerfiles
            if (-not (Test-Path ".dockerignore")) {  # التأكد من وجود .dockerignore لمنع نسخ .env و.git جوه صور Docker
                $dockerErrors.Add("Missing .dockerignore (required to prevent .env and .git leaking into images)")  # تسجيل غياب ملف الحماية
            }  # نهاية فحص .dockerignore
        }  # نهاية فحص Docker
        $t.Stop()  # إيقاف المؤقت
        if ($dockerErrors.Count -gt 0) {  # تقييم أخطاء الحاويات
            foreach ($de in $dockerErrors) { Write-Host "  ERROR: $de" -ForegroundColor Red }  # طباعة كل خطأ بوضوح
            Add-Result "5. Docker & Compose" "FAIL" $t.Elapsed.TotalSeconds "$($dockerErrors.Count) container config error(s)"  # تسجيل الفشل
            $HasFailure = $true  # منع التشغيل
        } else {  # لو طبقة الحاويات سليمة بالكامل
            Add-Result "5. Docker & Compose" "PASS" $t.Elapsed.TotalSeconds "Engine up; compose & Dockerfiles valid"  # تسجيل النجاح
        }  # نهاية تقييم المرحلة الخامسة
    }  # نهاية كتلة Docker

    # --- المرحلة 6: تشغيل الاختبارات الآلية (Unit Tests via pytest + تقرير تغطية اختياري) ---
    $t = [System.Diagnostics.Stopwatch]::StartNew()  # مؤقت المرحلة السادسة
    if ($Fast) {  # تخطي الاختبارات عند طلب الفحص السريع -Fast
        $t.Stop()  # إيقاف المؤقت
        Add-Result "6. Unit Tests" "SKIP" $t.Elapsed.TotalSeconds "Skipped (-Fast mode)"  # تسجيل التخطي
    } elseif ((Test-Tool "pytest") -or (Test-PythonModule "pytest")) {  # تشغيل pytest سواء كأمر مباشر أو عبر python -m
        Write-Host "[6/6] Running unit tests (pytest)..." -ForegroundColor Cyan  # إعلان بدء الاختبارات
        $pytestArgs = @("-q", "--tb=short", "--maxfail=5", "-W", "error::SyntaxWarning", "-o", "asyncio_default_fixture_loop_scope=function")  # إعدادات pytest احترافية
        $covActive = $false  # مؤشر لمعرفة هل تقرير التغطية اشتغل فعلياً
        if ($Coverage) {  # تفعيل قياس تغطية السطور لو المستخدم مرّر -Coverage
            if (Test-PythonModule "pytest_cov") {  # التأكد من تثبيت pytest-cov قبل إضافة معاملاته
                $pytestArgs += @("--cov=app", "--cov-report=term-missing")  # إظهار نسبة التغطية وأرقام أي سطر لسه متجربش في app/
                $covActive = $true  # تفعيل مؤشر التغطية
            } else {  # لو pytest-cov مش متثبتة ننبّه المستخدم ونكمّل الاختبارات عادي
                Write-Host "  INFO: Install 'pytest-cov' for line coverage (python -m pip install pytest-cov)" -ForegroundColor Yellow  # أمر التثبيت
            }  # نهاية فحص pytest-cov
        }  # نهاية إعداد التغطية
        if (Test-Tool "pytest") {  # تشغيل pytest بالأمر المباشر لو متاح
            & pytest @pytestArgs  # تنفيذ الاختبارات
        } else {  # أو عبر مفسر بايثون النشط
            & python -m pytest @pytestArgs  # تنفيذ الاختبارات كموديول
        }  # نهاية اختيار طريقة التشغيل
        $pytestExit = $LASTEXITCODE  # حفظ كود خروج pytest
        $t.Stop()  # إيقاف المؤقت
        if ($pytestExit -ne 0) {  # عند فشل أي اختبار وحدة
            Add-Result "6. Unit Tests" "FAIL" $t.Elapsed.TotalSeconds "Unit test failures detected"  # تسجيل الفشل
            $HasFailure = $true  # منع نشر كود يكسر الاختبارات
        } else {  # عند نجاح جميع الاختبارات
            $testDetail = if ($covActive) { "All tests passed (with line coverage)" } else { "All tests passed" }  # توضيح حالة التغطية في الجدول
            Add-Result "6. Unit Tests" "PASS" $t.Elapsed.TotalSeconds $testDetail  # تسجيل النجاح
        }  # نهاية تقييم الاختبارات
    } else {  # لو pytest مش مثبتة
        $t.Stop()  # إيقاف المؤقت
        $statusPytest = if ($Strict) { $HasFailure = $true; "FAIL" } else { "SKIP" }  # فشل في الصارم أو تخطي في العادي
        Add-Result "6. Unit Tests" $statusPytest $t.Elapsed.TotalSeconds "pytest not installed (optional)"  # تسجيل الحالة
    }  # نهاية المرحلة السادسة

    # --- عرض جدول التقرير النهائي واتخاذ قرار التشغيل ---
    $Stopwatch.Stop()  # إيقاف المؤقت الكلي للسكريبت
    Write-Host ""  # فاصل قبل الجدول
    $Results | Format-Table -AutoSize | Out-Host  # عرض جدول منظم بجميع المراحل وحالاتها وزمن كل منها
    $totalSec = [math]::Round($Stopwatch.Elapsed.TotalSeconds, 2)  # حساب إجمالي زمن الفحص بالثواني

    if ($HasFailure) {  # لو فشلت أي بوابة حرجة
        Write-Host "PRE-FLIGHT FAILED in ${totalSec}s - FIX ERRORS BEFORE BUILDING DOCKER!" -ForegroundColor Red  # رسالة إيقاف واضحة
        exit 1  # الخروج بكود 1 لوقف أي سكريبت أو CI يعتمد عليه
    }  # نهاية حالة الفشل

    Write-Host "ALL QUALITY & SECURITY GATES PASSED in ${totalSec}s - SAFE FOR DOCKER!" -ForegroundColor Green  # إعلان النجاح الكامل

    if ($Up) {  # تشغيل Docker Compose تلقائياً لو المستخدم طلب -Up وكل البوابات عدّت 100%
        Write-Host "Launching Docker Compose..." -ForegroundColor Cyan  # إعلان بدء البناء والتشغيل
        if ($HasDevProfile) {  # تفعيل dev profile تلقائياً لو متعرف في docker-compose.yml
            & docker compose --profile dev up -d --build  # بناء وتشغيل كل الخدمات بما فيها ngrok
        } else {  # التشغيل القياسي
            & docker compose up -d --build  # بناء وتشغيل الخدمات الأساسية
        }  # نهاية فحص البروفايل
        exit $LASTEXITCODE  # إرجاع كود خروج Docker مباشرة
    }  # نهاية التشغيل التلقائي
} finally {  # ضمان استعادة المسار الأصلي للمستخدم في PowerShell دائماً حتى لو السكريبت فشل أو اتلغى بـ Ctrl+C
    Pop-Location  # العودة للمجلد الأصلي
}  # نهاية السكريبت