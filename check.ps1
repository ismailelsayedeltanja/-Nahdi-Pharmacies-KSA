<# Production Shift-Left Pre-Flight Quality & Security Gate for Nahdi RAG #>  # سكريبت فحص شامل للأمان والجودة قبل بناء وتشغيل Docker

param(  # تعريف معاملات التشغيل للتحكم في وضع الفحص حسب الحاجة
    [switch]$Fix,  # تفعيل الإصلاح التلقائي لمشاكل الكود عبر Ruff (مثل .\check.ps1 -Fix)
    [switch]$Strict,  # وضع صارم يفشل السكريبت عند غياب أي أداة فحص أو وجود تحذيرات أمنية/أنواع
    [switch]$Fast,  # وضع سريع يتخطى الاختبارات وفحص الأنواع لفحص فوري في ثوانٍ
    [switch]$Up  # تشغيل docker compose تلقائياً إذا نجحت جميع مراحل الفحص بنسبة 100%
)  # نهاية تعريف المعاملات

Set-StrictMode -Version Latest  # تفعيل الوضع الصارم في PowerShell لكشف أي متغير غير معرّف داخل السكريبت نفسه
$ErrorActionPreference = "Continue"  # منع توقف PowerShell 5.1 الكاذب بسبب تحذيرات stderr مع فحص LASTEXITCODE يدوياً
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8  # توحيد ترميز المخرجات إلى UTF-8 لعرض النصوص العربية والرموز بشكل سليم

$ProjectRoot = if ($PSScriptRoot) { $PSScriptRoot } else { (Get-Location).Path }  # تحديد المسار الجذري للمشروع بدقة سواء شُغّل مباشرة أو من مجلد آخر
Push-Location $ProjectRoot  # الانتقال لمجلد المشروع لضمان صحة المسارات النسبية أثناء الفحص

$TargetDirs = @(@("app", "streamlit_app", "scripts", "tests") | Where-Object { Test-Path $_ })  # تغليف المجلدات بـ @() لضمان بقائها مصفوفة دائماً حتى لو وُجد مجلد واحد
$Stopwatch = [System.Diagnostics.Stopwatch]::StartNew()  # بدء مؤقت عالي الدقة لحساب الزمن الكلي للفحص
$Results = New-Object System.Collections.Generic.List[object]  # قائمة لتسجيل نتيجة وزمن كل مرحلة لعرض جدول ملخص نهائي
$HasFailure = $false  # مؤشر عام يحدد هل فشلت أي مرحلة حرجة تمنع تشغيل Docker
$HasDevProfile = (Test-Path "docker-compose.yml") -and (Select-String -Path "docker-compose.yml" -Pattern "profiles:\s*\[.*dev.*\]" -Quiet)  # كشف وجود dev profile تلقائياً لمنع التعارض في الإنتاج

function Add-Result {  # دالة مساعدة لتسجيل حالة كل مرحلة في التقرير النهائي بشكل موحد
    param(  # معاملات نتيجة المرحلة
        [string]$Stage,  # اسم المرحلة الهندسية
        [string]$Status,  # الحالة النهائية (PASS / WARN / SKIP / FAIL)
        [double]$Seconds,  # الزمن المستغرق بالثواني
        [string]$Detail  # ملخص قصير لنتيجة المرحلة
    )  # نهاية معاملات الدالة
    $Results.Add([PSCustomObject]@{  # إضافة كائن منظم إلى قائمة النتائج
        Stage   = $Stage  # حفظ اسم المرحلة
        Status  = $Status  # حفظ الحالة
        TimeSec = [math]::Round($Seconds, 2)  # تقريب الزمن لرقمين عشريين
        Detail  = $Detail  # حفظ التفاصيل
    })  # نهاية الإضافة للقائمة
}  # نهاية دالة Add-Result

function Test-Tool {  # دالة سريعة للتحقق من وجود أداة معينة في PATH
    param([string]$Name)  # اسم الأمر المطلوب فحصه
    return $null -ne (Get-Command $Name -ErrorAction SilentlyContinue)  # إرجاع True إذا كانت الأداة متاحة
}  # نهاية دالة Test-Tool

function Invoke-Ruff {  # دالة تشغيل Ruff مع عزل المخرجات عن كود الخروج عبر Out-Host
    param([string[]]$RuffArgs)  # معاملات التشغيل الممررة إلى Ruff
    if (Test-Tool "ruff") {  # الأولوية لنسخة ruff المثبتة محلياً لأنها فورية
        & ruff @RuffArgs | Out-Host  # طباعة نتائج ruff مباشرة للشاشة لمنع اختلاطها مع قيمة الإرجاع
        return [int]$LASTEXITCODE  # إرجاع كود الخروج الرقمي الصافي (0 عند النجاح)
    }  # نهاية حالة ruff المحلي
    if (Test-Tool "uvx") {  # البديل الحديث: تشغيل ruff معزولاً عبر Astral uvx
        & uvx ruff @RuffArgs | Out-Host  # طباعة النتائج مباشرة للشاشة بدون تلويث الـ Pipeline
        return [int]$LASTEXITCODE  # إرجاع كود الخروج الرقمي الصافي
    }  # نهاية حالة uvx
    return -1  # إرجاع -1 للإشارة إلى أن الأداة غير متوفرة حالياً
}  # نهاية دالة Invoke-Ruff

try {  # بدء كتلة التنفيذ المحمية لضمان العودة للمسار الأصلي في finally مهما حدث
    Write-Host ""  # سطر فارغ لترتيب المخرجات بصرياً
    Write-Host "=== Nahdi RAG Production Pre-Flight Gate (Target: Python 3.11 / Docker) ===" -ForegroundColor Cyan  # ترويسة بوابة الجودة

    # --- المرحلة 1: فحص ترميز UTF-8 وسلامة بناء جملة Python ---
    $t = [System.Diagnostics.Stopwatch]::StartNew()  # مؤقت المرحلة الأولى
    Write-Host "[1/6] Checking UTF-8 encoding & Python syntax..." -ForegroundColor Cyan  # إعلان بدء المرحلة الأولى
    $badEncoding = New-Object System.Collections.Generic.List[string]  # قائمة آمنة لحفظ أي ملف بايثون بترميز معطوب أو BOM
    $utf8Strict = New-Object System.Text.UTF8Encoding($false, $true)  # مفسر UTF-8 صارم يرفض البايتات التالفة تلقائياً
    foreach ($dir in $TargetDirs) {  # المرور على جميع مجلدات الكود المستهدفة
        $pyFiles = @(Get-ChildItem -Path $dir -Recurse -Filter "*.py" -File -ErrorAction SilentlyContinue)  # تغليف بـ @() لمنع خطأ foreach على null في PS 5.1
        foreach ($pf in $pyFiles) {  # فحص كل ملف بايثون على حدة
            try {  # محاولة فك ترميز الملف بـ UTF-8 الصارم
                $raw = [System.IO.File]::ReadAllBytes($pf.FullName)  # قراءة بايتات الملف الخام
                [void]$utf8Strict.GetString($raw)  # التحقق من سلامة الترميز (ضروري مع التعليقات العربية)
                if ($raw.Length -ge 3 -and $raw[0] -eq 0xEF -and $raw[1] -eq 0xBB -and $raw[2] -eq 0xBF) {  # كشف وجود UTF-8 BOM الذي يربك بعض أدوات Linux
                    $badEncoding.Add("$($pf.FullName) (UTF-8 BOM detected)")  # تسجيل تحذير وجود BOM
                }  # نهاية فحص BOM
            } catch {  # في حال كان الملف بترميز Windows-1256 أو غير UTF-8
                $badEncoding.Add("$($pf.FullName) (Invalid UTF-8)")  # تسجيل الملف التالف
            }  # نهاية التقاط خطأ الترميز
        }  # نهاية حلقة الملفات
    }  # نهاية حلقة المجلدات

    $compileExit = 0  # تهيئة كود خروج الفحص التركيبي
    if ($TargetDirs.Count -gt 0) {  # التأكد من وجود مجلدات كود قبل تشغيل compileall
        & python -m compileall -q @TargetDirs  # فحص SyntaxError وIndentationError في جميع ملفات المشروع
        $compileExit = $LASTEXITCODE  # حفظ كود خروج الفحص التركيبي
    }  # نهاية فحص compileall
    $t.Stop()  # إيقاف مؤقت المرحلة
    if ($compileExit -ne 0 -or $badEncoding.Count -gt 0) {  # التحقق من نجاح الترميز والـ Syntax معاً
        foreach ($be in $badEncoding) { Write-Host "  ERROR: $be" -ForegroundColor Red }  # طباعة الملفات ذات الترميز الخاطئ
        Add-Result "1. Syntax & UTF-8" "FAIL" $t.Elapsed.TotalSeconds "Syntax or encoding error"  # تسجيل فشل المرحلة
        $HasFailure = $true  # تفعيل مؤشر الفشل لإيقاف النشر
    } else {  # في حال سلامة كل الملفات
        Add-Result "1. Syntax & UTF-8" "PASS" $t.Elapsed.TotalSeconds "All .py files valid UTF-8 & syntax"  # تسجيل نجاح المرحلة
    }  # نهاية تقييم المرحلة الأولى

    # --- المرحلة 2: فحص الأخطاء القاتلة، مشاكل Async، وثغرات SAST عبر Ruff (هدف Python 3.11) ---
    $t = [System.Diagnostics.Stopwatch]::StartNew()  # مؤقت المرحلة الثانية
    Write-Host "[2/6] Running Ruff (py311 fatal bugs, FastAPI async & SAST security)..." -ForegroundColor Cyan  # إعلان بدء فحص Ruff
    $ruffRules = if ($Strict) { "E9,F63,F7,F82,B,ASYNC,S" } else { "E9,F63,F7,F82,ASYNC,S105,S106,S307,S608" }  # قواعد قاتلة وأمنية (حقن SQL، eval، أسرار، async)
    $ruffCmdArgs = @("check") + $TargetDirs + @("--target-version", "py311", "--select", $ruffRules)  # مطابقة قواعد الفحص لإصدار Python 3.11 داخل Docker
    if ($Fix) { $ruffCmdArgs += "--fix" }  # إضافة الإصلاح التلقائي عند تمرير -Fix
    $ruffExit = Invoke-Ruff -RuffArgs $ruffCmdArgs  # تشغيل Ruff عبر النسخة المحلية أو uvx
    $t.Stop()  # إيقاف المؤقت
    if ($ruffExit -eq -1) {  # إذا لم يكن Ruff أو uvx متوفراً
        $statusRuff = if ($Strict) { $HasFailure = $true; "FAIL" } else { "SKIP" }  # فشل في الوضع الصارم أو تخطي مرن في العادي
        Write-Host "  INFO: Install 'ruff' or 'uv' for instant py311 bug & security checks (pip install ruff)" -ForegroundColor Yellow  # إرشاد للتثبيت
        Add-Result "2. Ruff (py311+SAST)" $statusRuff $t.Elapsed.TotalSeconds "ruff/uvx not installed"  # تسجيل الحالة
    } elseif ($ruffExit -ne 0) {  # في حال اكتشاف أخطاء قاتلة أو ثغرات حقيقية
        Add-Result "2. Ruff (py311+SAST)" "FAIL" $t.Elapsed.TotalSeconds "Fatal bugs or security issues found"  # تسجيل الفشل
        $HasFailure = $true  # منع تشغيل Docker قبل الإصلاح
    } else {  # في حال خلو الكود من الأخطاء
        Add-Result "2. Ruff (py311+SAST)" "PASS" $t.Elapsed.TotalSeconds "Clean against py311 + security rules"  # تسجيل النجاح
    }  # نهاية المرحلة الثانية

    # --- المرحلة 3: فحص تسريب المفاتيح السرية ونظافة Git (DevSecOps Secret Gate) ---
    $t = [System.Diagnostics.Stopwatch]::StartNew()  # مؤقت المرحلة الثالثة
    Write-Host "[3/6] Scanning for leaked API keys & .env git tracking..." -ForegroundColor Cyan  # إعلان بدء الفحص الأمني للأسرار
    $secretHits = New-Object System.Collections.Generic.List[string]  # قائمة لتسجيل أي تسريب مكتشف
    if ((Test-Tool "git") -and (Test-Path ".git")) {  # التحقق من أن .env غير متتبَّع في Git حتى لا يُرفع لـ GitHub
        & git ls-files --error-unmatch ".env" 2>$null | Out-Null  # فحص هل ملف .env داخل فهرس Git
        if ($LASTEXITCODE -eq 0) {  # إذا كان .env متتبعاً فهذه ثغرة تسريب خطيرة
            $secretHits.Add("CRITICAL: '.env' is tracked in Git! Run: git rm --cached .env")  # تسجيل تنبيه حرج مع أمر الإصلاح
        }  # نهاية فحص .env
    }  # نهاية فحص Git

    $secretPatterns = @(  # أنماط Regex لأشهر المفاتيح السرية المستخدمة في مشاريع AI وCloud
        @{ Name = "Groq API Key"; Pattern = "gsk_[A-Za-z0-9]{20,}" },  # كشف مفتاح Groq المسرب
        @{ Name = "OpenAI Key"; Pattern = "sk-[A-Za-z0-9]{20,}" },  # كشف مفتاح OpenAI المسرب
        @{ Name = "GitHub Token"; Pattern = "gh[pousr]_[A-Za-z0-9]{20,}" },  # كشف توكن GitHub المسرب
        @{ Name = "Google API Key"; Pattern = "AIza[0-9A-Za-z\-_]{35}" },  # كشف مفتاح Google المسرب
        @{ Name = "Private Key Block"; Pattern = "-----BEGIN (RSA |EC |OPENSSH )?PRIVATE KEY-----" }  # كشف المفاتيح الخاصة
    )  # نهاية مصفوفة الأنماط
    $scanDirs = @($TargetDirs) + @(if (Test-Path "docker") { "docker" })  # تجميع آمن لمجلدات الفحص كمصفوفة دائماً
    foreach ($dir in $scanDirs) {  # المرور على المجلدات المستهدفة
        $codeFiles = @(Get-ChildItem -Path $dir -Recurse -File -ErrorAction SilentlyContinue)  # تغليف بـ @() لحماية حلقة foreach من null
        foreach ($cf in $codeFiles) {  # فحص كل ملف ضد جميع أنماط الأسرار
            foreach ($sp in $secretPatterns) {  # اختبار كل نمط مفتاح سري
                $matchesFound = @(Select-String -Path $cf.FullName -Pattern $sp.Pattern -ErrorAction SilentlyContinue)  # البحث السريع داخل الملف وتغليفه كمصفوفة
                if ($matchesFound.Count -gt 0) {  # في حال العثور على مفتاح حقيقي داخل الكود
                    $secretHits.Add("LEAK [$($sp.Name)] in $($cf.FullName):$($matchesFound[0].LineNumber)")  # تسجيل المسار ورقم السطر بدون طباعة المفتاح نفسه
                }  # نهاية تسجيل التسريب
            }  # نهاية حلقة الأنماط
        }  # نهاية حلقة الملفات
    }  # نهاية حلقة المجلدات
    $t.Stop()  # إيقاف المؤقت
    if ($secretHits.Count -gt 0) {  # إذا تم اكتشاف أي تسريب سري
        foreach ($sh in $secretHits) { Write-Host "  $sh" -ForegroundColor Red }  # طباعة التحذيرات باللون الأحمر
        Add-Result "3. Secret Scan" "FAIL" $t.Elapsed.TotalSeconds "$($secretHits.Count) secret/git issue(s)"  # تسجيل فشل الفحص الأمني
        $HasFailure = $true  # إيقاف العملية لحماية المفاتيح
    } else {  # في حال نظافة الكود من الأسرار
        Add-Result "3. Secret Scan" "PASS" $t.Elapsed.TotalSeconds "No hardcoded keys; .env safe"  # تسجيل النجاح
    }  # نهاية المرحلة الثالثة

    # --- المرحلة 4: فحص الأنواع الساكنة (Static Type Check via mypy) ---
    $t = [System.Diagnostics.Stopwatch]::StartNew()  # مؤقت المرحلة الرابعة
    if ($Fast) {  # تخطي فحص الأنواع في الوضع السريع -Fast
        $t.Stop()  # إيقاف المؤقت
        Add-Result "4. Type Check" "SKIP" $t.Elapsed.TotalSeconds "Skipped (-Fast mode)"  # تسجيل التخطي
    } elseif (Test-Tool "mypy") {  # تشغيل mypy إذا كان مثبتاً لاكتشاف تعارض الـ Schemas والأنواع
        Write-Host "[4/6] Running static type check (mypy on app/)..." -ForegroundColor Cyan  # إعلان بدء فحص الأنواع
        $localPyVer = ([string](& python -c "import sys; print(sys.version_info.major, sys.version_info.minor, sep=chr(46))")).Trim()
        & mypy app --python-version $localPyVer --ignore-missing-imports --follow-imports=silent --no-error-summary
        $mypyExit = $LASTEXITCODE  # حفظ نتيجة الفحص
        $t.Stop()  # إيقاف المؤقت
        if ($mypyExit -ne 0) {  # تقييم نتيجة mypy
            $statusMypy = if ($Strict) { $HasFailure = $true; "FAIL" } else { "WARN" }  # تحذير في الوضع العادي وفشل في الصارم
            Add-Result "4. Type Check" $statusMypy $t.Elapsed.TotalSeconds "Type mismatches detected"  # تسجيل النتيجة
        } else {  # في حال تطابق الأنواع
            Add-Result "4. Type Check" "PASS" $t.Elapsed.TotalSeconds "Zero mypy errors"  # تسجيل النجاح
        }  # نهاية التقييم
    } else {  # إذا لم يكن mypy مثبتاً
        $t.Stop()  # إيقاف المؤقت
        $statusMypy = if ($Strict) { $HasFailure = $true; "FAIL" } else { "SKIP" }  # معالجة الغياب حسب وضع الصرامة
        Add-Result "4. Type Check" $statusMypy $t.Elapsed.TotalSeconds "mypy not installed (optional)"  # تسجيل الحالة
    }  # نهاية المرحلة الرابعة

    # --- المرحلة 5: التحقق من جاهزية Docker وصحة docker-compose.yml وملفات Dockerfile ---
    $t = [System.Diagnostics.Stopwatch]::StartNew()  # مؤقت المرحلة الخامسة
    Write-Host "[5/6] Validating Docker daemon, Compose & Dockerfiles..." -ForegroundColor Cyan  # إعلان بدء فحص الحاويات
    $dockerErrors = New-Object System.Collections.Generic.List[string]  # قائمة أخطاء طبقة الحاويات
    if (-not (Test-Tool "docker")) {  # التأكد من تثبيت Docker CLI
        $dockerErrors.Add("docker CLI not found in PATH")  # تسجيل غياب Docker
    } else {  # فحص ملفات Compose وDockerfiles
        & docker info 2>$null | Out-Null  # فحص هل Docker Desktop يعمل فعلياً في الخلفية
        if ($LASTEXITCODE -ne 0) {  # تنبيه واضح بدلاً من خطأ Pipe غامض
            $dockerErrors.Add("Docker Engine is not running (start Docker Desktop first)")  # رسالة توجيهية واضحة
        }  # نهاية فحص محرك Docker
        & docker compose config -q  # التحقق من صحة docker-compose.yml لوضع الإنتاج الأساسي
        if ($LASTEXITCODE -ne 0) { $dockerErrors.Add("docker-compose.yml invalid in prod profile") }  # تسجيل خطأ ملف الإنتاج
        if ($HasDevProfile) {  # فحص ملف التطوير فقط إذا كان dev profile معرفاً في Compose
            & docker compose --profile dev config -q  # التحقق من صحة docker-compose.yml مع خدمة ngrok
            if ($LASTEXITCODE -ne 0) { $dockerErrors.Add("docker-compose.yml invalid in dev profile") }  # تسجيل خطأ ملف التطوير
        }  # نهاية فحص dev profile
        foreach ($df in @("docker/Dockerfile.api", "docker/Dockerfile.streamlit")) {  # فحص وجود ملفات البناء الأساسية
            if (-not (Test-Path $df)) { $dockerErrors.Add("Missing Dockerfile: $df") }  # تسجيل غياب أي Dockerfile
            elseif (Test-Tool "hadolint") {  # تشغيل hadolint تلقائياً لفحص أمان الـ Dockerfile إن وُجدت
                & hadolint --failure-threshold error $df  # فحص أفضل ممارسات الأمان في الـ Dockerfile
                if ($LASTEXITCODE -ne 0) { $dockerErrors.Add("hadolint error in $df") }  # تسجيل خطأ hadolint
            }  # نهاية فحص hadolint
        }  # نهاية حلقة Dockerfiles
    }  # نهاية فحص Docker
    $t.Stop()  # إيقاف المؤقت
    if ($dockerErrors.Count -gt 0) {  # تقييم أخطاء الحاويات
        foreach ($de in $dockerErrors) { Write-Host "  ERROR: $de" -ForegroundColor Red }  # طباعة كل خطأ بوضوح
        Add-Result "5. Docker & Compose" "FAIL" $t.Elapsed.TotalSeconds "$($dockerErrors.Count) container config error(s)"  # تسجيل الفشل
        $HasFailure = $true  # منع التشغيل
    } else {  # في حال سلامة إعدادات Docker
        Add-Result "5. Docker & Compose" "PASS" $t.Elapsed.TotalSeconds "Engine up; compose & Dockerfiles valid"  # تسجيل النجاح
    }  # نهاية المرحلة الخامسة

    # --- المرحلة 6: تشغيل الاختبارات الآلية (Unit Tests via pytest) ---
    $t = [System.Diagnostics.Stopwatch]::StartNew()  # مؤقت المرحلة السادسة
    if ($Fast) {  # تخطي الاختبارات عند طلب الفحص الفوري -Fast
        $t.Stop()  # إيقاف المؤقت
        Add-Result "6. Unit Tests" "SKIP" $t.Elapsed.TotalSeconds "Skipped (-Fast mode)"  # تسجيل التخطي
    } elseif (Test-Tool "pytest") {  # تشغيل pytest إذا كانت مثبتة
        Write-Host "[6/6] Running unit tests (pytest)..." -ForegroundColor Cyan  # إعلان بدء الاختبارات
        & pytest -q --maxfail=3 -o asyncio_default_fixture_loop_scope=function  # تشغيل الاختبارات بنطاق function صريح لإزالة تحذير pytest-asyncio
        $pytestExit = $LASTEXITCODE  # حفظ نتيجة الاختبارات
        $t.Stop()  # إيقاف المؤقت
        if ($pytestExit -ne 0) {  # عند فشل أي اختبار وحدة
            Add-Result "6. Unit Tests" "FAIL" $t.Elapsed.TotalSeconds "Unit test failures detected"  # تسجيل الفشل
            $HasFailure = $true  # منع نشر كود يكسر الاختبارات
        } else {  # عند نجاح جميع الاختبارات
            Add-Result "6. Unit Tests" "PASS" $t.Elapsed.TotalSeconds "All tests passed"  # تسجيل النجاح
        }  # نهاية تقييم الاختبارات
    } else {  # في حال عدم تثبيت pytest
        $t.Stop()  # إيقاف المؤقت
        $statusPytest = if ($Strict) { $HasFailure = $true; "FAIL" } else { "SKIP" }  # التعامل حسب وضع الصرامة
        Add-Result "6. Unit Tests" $statusPytest $t.Elapsed.TotalSeconds "pytest not installed (optional)"  # تسجيل الحالة
    }  # نهاية المرحلة السادسة

    # --- عرض جدول التقرير النهائي واتخاذ قرار التشغيل ---
    $Stopwatch.Stop()  # إيقاف المؤقت الكلي للسكريبت
    Write-Host ""  # فاصل قبل الجدول
    $Results | Format-Table -AutoSize | Out-Host  # عرض جدول منظم بجميع المراحل وحالاتها وزمن كل منها
    $totalSec = [math]::Round($Stopwatch.Elapsed.TotalSeconds, 2)  # حساب إجمالي زمن الفحص بالثواني

    if ($HasFailure) {  # في حال فشل أي بوابة حرجة
        Write-Host "PRE-FLIGHT FAILED in ${totalSec}s - FIX ERRORS BEFORE BUILDING DOCKER!" -ForegroundColor Red  # رسالة إيقاف واضحة
        exit 1  # الخروج بكود خطأ 1 لوقف أي سكريبت أو CI يعتمد عليه
    }  # نهاية حالة الفشل

    Write-Host "ALL QUALITY & SECURITY GATES PASSED in ${totalSec}s - SAFE FOR DOCKER!" -ForegroundColor Green  # إعلان النجاح الكامل

    if ($Up) {  # في حال طلب المستخدم التشغيل التلقائي بعد نجاح الفحص (.\check.ps1 -Up)
        Write-Host "Launching Docker Compose..." -ForegroundColor Cyan  # إعلان بدء بناء وتشغيل الحاويات
        if ($HasDevProfile) {  # تفعيل dev profile تلقائياً إذا كان معرفاً في docker-compose.yml
            & docker compose --profile dev up -d --build  # بناء وتشغيل جميع الخدمات بما فيها ngrok
        } else {  # التشغيل القياسي إذا لم يوجد dev profile
            & docker compose up -d --build  # بناء وتشغيل الخدمات الأساسية
        }  # نهاية فحص البروفايل
        exit $LASTEXITCODE  # إرجاع كود خروج Docker مباشرة
    }  # نهاية التشغيل التلقائي
} finally {  # ضمان استعادة المسار الأصلي للمستخدم في PowerShell دائماً
    Pop-Location  # العودة للمجلد الذي كان يقف فيه المستخدم قبل التشغيل
}  