<# Nahdi Advanced RAG - Production Zero-Touch Orchestrator (Windows PowerShell 5.1 & 7+) #>  # مشغّل إنتاجي ذكي يدير الفحص، البناء، قواعد البيانات، التغذية، والنفق تلقائياً

param(  # معاملات تشغيل اختيارية للتحكم الكامل بسلوك السكريبت في التطوير أو الإنتاج
    [switch]$Prod,  # وضع الإنتاج: يتجاهل ngrok ويشغل الخدمات الأساسية والواجهة فقط
    [switch]$ForceRebuild,  # إجبار إعادة بناء صور API وStreamlit حتى لو لم تتغير بصمة الملفات
    [switch]$SkipChecks,  # تخطي تشغيل بوابة الفحص السريع check.ps1 عند الحاجة
    [switch]$NoSeed,  # تخطي التغذية التلقائية لقاعدة المعرفة إذا كانت Qdrant فارغة
    [int]$ReadyTimeoutSec = 120  # مهلة انتظار جاهزية الـ API بالثواني (120 ثانية مناسبة لتحميل FastEmbed لأول مرة)
)  # نهاية تعريف المعاملات

Set-StrictMode -Version Latest  # تفعيل الوضع الصارم لمنع أخطاء المتغيرات غير المعرّفة داخل السكريبت
$ErrorActionPreference = "Continue"  # منع توقف PowerShell 5.1 الكاذب بسبب stderr مع فحص LASTEXITCODE يدوياً بدقة
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8  # ضبط ترميز الإخراج لـ UTF-8 لعرض الرموز والنصوص بوضوح
$env:DOCKER_BUILDKIT = "1"  # تفعيل محرك BuildKit الحديث لبناء صور Docker بشكل متوازٍ وبكاش أسرع
$env:COMPOSE_DOCKER_CLI_BUILD = "1"  # إجبار Docker Compose على استخدام محرك CLI BuildKit بدلاً من البناء التقليدي

$ProjectRoot = if ($PSScriptRoot) { $PSScriptRoot } else { (Get-Location).Path }  # تحديد المسار الجذري للمشروع بأمان
$TotalWatch = [System.Diagnostics.Stopwatch]::StartNew()  # مؤقت لحساب إجمالي زمن الإقلاع الكامل للنظام
$StateFile = ".run_state.json"  # ملف حفظ البصمات الرقمية لتجنب إعادة البناء غير الضرورية
$HasDevProfile = (Test-Path "docker-compose.yml") -and (Select-String -Path "docker-compose.yml" -Pattern "profiles:\s*\[.*dev.*\]" -Quiet)  # كشف وجود dev profile تلقائياً لضمان التوافق

function Invoke-DockerCompose {  # دالة موحدة لتشغيل docker compose مع فحص كود الخروج الحقيقي ومنع الفشل الصامت
    param(  # معاملات استدعاء Docker Compose
        [string[]]$ComposeArgs,  # مصفوفة الأوامر الممررة إلى docker compose
        [switch]$WithDevProfile,  # تفعيل --profile dev عند التعامل مع خدمة ngrok
        [switch]$AllowFailure  # السماح بالاستمرار في حال فشل أمر غير حرج مثل exec اختياري
    )  # نهاية المعاملات
    $fullArgs = @("compose")  # بدء بناء مصفوفة معاملات أمر docker
    if ($WithDevProfile -and $HasDevProfile) { $fullArgs += @("--profile", "dev") }  # إضافة dev profile فقط إذا كان معرفاً في ملف Compose
    $fullArgs += $ComposeArgs  # إلحاق أوامر التشغيل المطلوبة
    & docker @fullArgs  # تنفيذ الأمر مباشرة عبر docker CLI
    $code = $LASTEXITCODE  # التقاط كود الخروج الفعلي فوراً
    if (($code -ne 0) -and (-not $AllowFailure)) { throw "docker $($fullArgs -join ' ') failed with exit code $code." }  # إيقاف التنفيذ فوراً عند فشل أمر حرج
    return $code  # إرجاع كود الخروج للمستدعي
}  # نهاية دالة Invoke-DockerCompose

function Test-DockerReady {  # دالة التحقق من جاهزية محرك Docker Desktop للعمل
    & docker info 2>$null | Out-Null  # اختبار استجابة Docker Engine بدون طباعة مخرجات مزعجة
    return ($LASTEXITCODE -eq 0)  # إرجاع True إذا كان المحرك يعمل بنجاح
}  # نهاية دالة Test-DockerReady

function Get-ContainerState {  # دالة تجلب الحالة الدقيقة للكونتينر (running / exited / restarting / missing)
    param(  # معاملات الفحص
        [string]$ServiceName,  # اسم الخدمة داخل docker-compose.yml
        [switch]$WithDevProfile  # تفعيل ملف dev عند فحص ngrok
    )  # نهاية المعاملات
    $psArgs = @("compose")  # تهيئة أمر compose ps
    if ($WithDevProfile -and $HasDevProfile) { $psArgs += @("--profile", "dev") }  # تمرير dev profile عند الحاجة
    $psArgs += @("ps", "-a", "-q", $ServiceName)  # جلب معرف الحاوية حتى لو كانت متوقفة أو منهارة
    $cid = (& docker @psArgs 2>$null | Select-Object -First 1)  # قراءة أول معرف حاوية مطابق للخدمة
    if ([string]::IsNullOrWhiteSpace($cid)) { return "missing" }  # إرجاع missing إذا لم تُنشأ الحاوية بعد
    $status = (& docker inspect -f "{{.State.Status}}" $cid 2>$null | Select-Object -First 1)  # الاستعلام عن الحالة الدقيقة من محرك Docker
    if ([string]::IsNullOrWhiteSpace($status)) { return "missing" }  # حالة احتياطية عند تعذر القراءة
    return $status.Trim().ToLower()  # إرجاع الحالة بحروف صغيرة موحدة
}  # نهاية دالة Get-ContainerState

function Get-EnvValue {  # دالة قراءة قيمة متغير من ملف .env مع تجاهل التعليقات وعلامات الاقتباس بأمان
    param([string]$Key)  # اسم المتغير المطلوب قراءته
    if (-not (Test-Path ".env")) { return "" }  # إرجاع نص فارغ إذا لم يوجد ملف .env بعد
    $line = Get-Content ".env" | Where-Object { $_ -match "^\s*$Key\s*=" } | Select-Object -First 1  # البحث عن السطر المطابق للمفتاح
    if (-not $line) { return "" }  # إرجاع نص فارغ إذا لم يوجد المفتاح
    $rawVal = ($line -split "=", 2)[1].Trim()  # استخراج الجزء الأيمن بعد علامة يساوي الأولى
    if ($rawVal -match '^"(.*)"' -or $rawVal -match "^'(.*)'") { return $Matches[1].Trim() }  # استخراج القيمة من داخل علامات الاقتباس إن وجدت
    return (($rawVal -split "\s+#", 2)[0]).Trim()  # إزالة أي تعليق جانبي في نهاية السطر وإرجاع القيمة الصافية
}  # نهاية دالة Get-EnvValue

function Get-FolderHash {  # دالة حساب بصمة SHA-256 حتمية لمحتوى ومسارات مجموعة ملفات ومجلدات لاكتشاف التغييرات بدقة
    param([string[]]$Paths)  # قائمة المسارات المراد حساب بصمتها المجمعة
    $entries = New-Object System.Collections.Generic.List[string]  # قائمة لتجميع أزواج (المسار النسبي + البصمة)
    foreach ($p in $Paths) {  # المرور على كل مسار مطلوب
        if (Test-Path $p -PathType Leaf) {  # معالجة الملف الفردي
            $fh = (Get-FileHash -Path $p -Algorithm SHA256).Hash  # حساب SHA-256 لمحتوى الملف
            $entries.Add("${p}:${fh}")  # دمج اسم الملف مع بصمته لاكتشاف إعادة التسمية أيضاً
        } elseif (Test-Path $p -PathType Container) {  # معالجة المجلد ومحتوياته الفرعية
            $files = @(Get-ChildItem -Path $p -Recurse -File | Where-Object { $_.FullName -notmatch "\\(__pycache__|\.pytest_cache)\\|\.pyc$" } | Sort-Object FullName)  # جلب كل الملفات بترتيب حتمي مع استبعاد الكاش
            foreach ($f in $files) {  # حساب البصمة لكل ملف داخل المجلد
                $rel = $f.FullName.Substring($ProjectRoot.Length).TrimStart("\")  # استخراج المسار النسبي للملف
                $fh = (Get-FileHash -Path $f.FullName -Algorithm SHA256).Hash  # حساب SHA-256 للملف
                $entries.Add("${rel}:${fh}")  # إضافة المسار النسبي والبصمة للقائمة
            }  # نهاية حلقة الملفات
        }  # نهاية فحص نوع المسار
    }  # نهاية حلقة المسارات
    $joined = ($entries -join "|")  # دمج جميع السجلات في سلسلة نصية واحدة موحدة
    $bytes = [System.Text.Encoding]::UTF8.GetBytes($joined)  # تحويل السلسلة إلى مصفوفة بايتات UTF-8
    $sha = [System.Security.Cryptography.SHA256]::Create()  # إنشاء كائن تشفير SHA-256
    try {  # ضمان تحرير موارد الكائن بعد الاستخدام
        return ([BitConverter]::ToString($sha.ComputeHash($bytes)) -replace "-", "")  # إرجاع البصمة النهائية بصيغة Hex
    } finally {  # تحرير الذاكرة دوماً
        $sha.Dispose()  # إغلاق كائن SHA-256 لمنع تسريب الموارد
    }  # نهاية التحرير
}  # نهاية دالة Get-FolderHash

Push-Location $ProjectRoot  # تثبيت مجلد العمل على جذر المشروع طوال مدة التشغيل
try {  # بدء الكتلة الرئيسية المحمية لضمان العودة للمسار الأصلي وتقارير أخطاء نظيفة
    # --- [0/8] التحقق المسبق من ملف .env وبوابة جودة الكود check.ps1 ---
    Write-Host "`n[0/8] Checking .env configuration & pre-flight quality gate..." -ForegroundColor Cyan  # إعلان بدء مرحلة التهيئة والتحقق
    if (-not (Test-Path ".env")) {  # إنشاء .env تلقائياً على الأجهزة الجديدة إذا لم يكن موجوداً
        if (Test-Path ".env.example") {  # التحقق من وجود القالب المرجعي
            Copy-Item ".env.example" ".env"  # نسخ القالب إلى .env
            Write-Host "  - Created .env from .env.example. Add your GROQ_API_KEY in .env." -ForegroundColor Yellow  # تنبيه لإدخال المفاتيح
        } else {  # التوقف إذا لم يوجد أي ملف إعدادات
            throw "Neither .env nor .env.example was found in $ProjectRoot."  # رسالة خطأ واضحة
        }  # نهاية فحص القالب
    }  # نهاية تهيئة .env

    $groqKey = Get-EnvValue "GROQ_API_KEY"  # قراءة مفتاح Groq للتحقق من جاهزية توليد الإجابات
    if ([string]::IsNullOrWhiteSpace($groqKey) -or $groqKey -like "*your_groq*") { Write-Host "  - WARNING: GROQ_API_KEY is empty or placeholder in .env." -ForegroundColor Yellow }  # تحذير مبكر بدون إيقاف
    $pgPass = Get-EnvValue "POSTGRES_PASSWORD"  # قراءة كلمة سر PostgreSQL الإلزامية
    if ([string]::IsNullOrWhiteSpace($pgPass)) { throw "POSTGRES_PASSWORD cannot be empty in .env (Postgres 16 rejects empty passwords)." }  # منع تشغيل Postgres بكلمة سر فارغة

    if ((-not $SkipChecks) -and (Test-Path ".\check.ps1")) {  # تشغيل بوابة الفحص السريع قبل إضاعة وقت بناء Docker
        Write-Host "  - Running pre-flight check (check.ps1 -Fast)..." -ForegroundColor Cyan  # إعلان بدء الفحص المسبق
        & .\check.ps1 -Fast  # فحص UTF-8 والـ Syntax وRuff والأسرار وCompose في ثوانٍ
        if ($LASTEXITCODE -ne 0) { throw "Pre-flight check failed. Fix the errors above before launching Docker." }  # إيقاف الإقلاع فوراً عند وجود خطأ كود
    }  # نهاية بوابة الفحص المسبق

    # --- [1/8] التأكد من تشغيل محرك Docker Desktop ---
    Write-Host "`n[1/8] Checking Docker Desktop..." -ForegroundColor Cyan  # إعلان بدء فحص محرك Docker
    if (-not (Test-DockerReady)) {  # محاولة تشغيل Docker Desktop تلقائياً إذا كان مغلقاً
        $dockerExe = Join-Path $env:ProgramFiles "Docker\Docker\Docker Desktop.exe"  # تحديد المسار القياسي لـ Docker Desktop ديناميكياً
        if (Test-Path $dockerExe) {  # التأكد من وجود الملف التنفيذي
            Write-Host "  - Starting Docker Desktop..." -ForegroundColor Yellow  # إشعار بدء التشغيل
            Start-Process $dockerExe  # إطلاق Docker Desktop في الخلفية
            $attempts = 0  # عداد محاولات الانتظار
            while ((-not (Test-DockerReady)) -and ($attempts -lt 60)) {  # انتظار حتى دقيقتين لجاهزية المحرك
                Start-Sleep -Seconds 2  # فاصل زمني ثانيتين بين كل فحص
                $attempts++  # زيادة العداد
                Write-Host "." -NoNewline  # طباعة نقطة تقدم بصرية
            }  # نهاية حلقة الانتظار
            Write-Host ""  # سطر جديد بعد نقاط التقدم
        }  # نهاية فحص وجود التنفيذي
        if (-not (Test-DockerReady)) { throw "Docker Desktop did not start in time. Open it manually and re-run." }  # إيقاف عند تعذر الإقلاع
    }  # نهاية فحص Docker
    Write-Host "  - Docker engine is running (BuildKit enabled)." -ForegroundColor Green  # تأكيد جاهزية المحرك

    # --- [2/8] تشغيل البنية التحتية للبيانات (Qdrant, PostgreSQL, Redis) ---
    Write-Host "`n[2/8] Checking core databases (Qdrant, PostgreSQL, Redis)..." -ForegroundColor Cyan  # إعلان بدء فحص قواعد البيانات
    $infraServices = @("qdrant", "postgres", "redis")  # قائمة الخدمات الدائمة (Stateful)
    $toStartInfra = @()  # قائمة الخدمات المتوقفة التي تحتاج تشغيل
    foreach ($svc in $infraServices) {  # فحص حالة كل قاعدة بيانات على حدة
        if ((Get-ContainerState -ServiceName $svc) -eq "running") {  # تخطي الخدمة إذا كانت تعمل بالفعل
            Write-Host "  - $svc : running (skipped)" -ForegroundColor DarkGray  # طباعة حالة التخطي
        } else {  # جدولة الخدمة للتشغيل
            Write-Host "  - $svc : starting..." -ForegroundColor Yellow  # طباعة حالة البدء
            $toStartInfra += $svc  # إضافتها لقائمة التشغيل
        }  # نهاية فحص الخدمة
    }  # نهاية حلقة القواعد
    if ($toStartInfra.Count -gt 0) { [void](Invoke-DockerCompose -ComposeArgs (@("up", "-d") + $toStartInfra)) }  # تشغيل القواعد المتوقفة فقط

    # --- [3/8] البناء الذكي حسب التغييرات لخدمة API ---
    $prevState = @{ api = ""; streamlit = ""; env = "" }  # الحالة المخزنة سابقاً للبصمات
    if (Test-Path $StateFile) {  # تحميل آخر حالة ناجحة إن وجدت
        try {  # قراءة آمنة لملف JSON
            $loaded = Get-Content $StateFile -Raw | ConvertFrom-Json  # تحليل ملف الحالة
            if ($loaded.PSObject.Properties["api"]) { $prevState.api = [string]$loaded.api }  # قراءة بصمة الـ API السابقة
            if ($loaded.PSObject.Properties["streamlit"]) { $prevState.streamlit = [string]$loaded.streamlit }  # قراءة بصمة الواجهة السابقة
            if ($loaded.PSObject.Properties["env"]) { $prevState.env = [string]$loaded.env }  # قراءة بصمة الإعدادات السابقة
        } catch {}  # تجاهل الملف التالف وإعادة حساب البصمات بنظافة
    }  # نهاية تحميل الحالة

    $curApiHash = Get-FolderHash -Paths @("app", "requirements.txt", "docker/Dockerfile.api", "alembic.ini", "pyproject.toml")  # بصمة كل ما يؤثر على صورة الـ API
    $curUiHash = Get-FolderHash -Paths @("streamlit_app", "docker/Dockerfile.streamlit")  # بصمة كل ما يؤثر على صورة Streamlit
    $curEnvHash = Get-FolderHash -Paths @(".env", "docker-compose.yml")  # بصمة ملفات البيئة والـ Compose

    Write-Host "`n[3/8] Checking API service..." -ForegroundColor Cyan  # إعلان بدء فحص وبناء خدمة الـ API
    $apiState = Get-ContainerState -ServiceName "api"  # فحص الحالة الحالية لحاوية الـ API
    $apiUpdated = $false  # مؤشر يحدد هل تم تحديث الحاوية
    if ($ForceRebuild -or ($apiState -ne "running") -or ($curApiHash -ne $prevState.api)) {  # إعادة البناء عند التغيير أو التوقف أو طلب ForceRebuild
        Write-Host "  - API changed, stopped, or forced -> rebuilding & starting..." -ForegroundColor Yellow  # إشعار بدء البناء
        [void](Invoke-DockerCompose -ComposeArgs @("up", "-d", "--build", "api"))  # بناء وتشغيل الـ API مع فحص النجاح
        $apiUpdated = $true  # تسجيل تحديث الـ API
    } elseif ($curEnvHash -ne $prevState.env) {  # إعادة إنشاء الحاوية فقط عند تغير .env أو Compose بدون إعادة Build
        Write-Host "  - .env/compose changed -> recreating api..." -ForegroundColor Yellow  # إشعار إعادة الإنشاء
        [void](Invoke-DockerCompose -ComposeArgs @("up", "-d", "--force-recreate", "api"))  # تطبيق متغيرات البيئة الجديدة فوراً
        $apiUpdated = $true  # تسجيل تحديث الـ API
    } else {  # في حال عدم وجود أي تغيير والحاوية تعمل
        Write-Host "  - api : unchanged & running (skipped)" -ForegroundColor DarkGray  # تخطي البناء لتوفير الوقت
    }  # نهاية فحص الـ API

    if ($apiUpdated) {  # ضمان صلاحيات مجلدات كاش الموديلات على الأجهزة الجديدة بعد التحديث
        [void](Invoke-DockerCompose -ComposeArgs @("exec", "-u", "root", "api", "sh", "-c", "mkdir -p /home/nahdi/.cache/fastembed /home/nahdi/.cache/huggingface && chown -R nahdi:nahdi /home/nahdi/.cache && chmod -R 775 /home/nahdi/.cache") -AllowFailure)  # ضبط صلاحيات مستخدم nahdi
    }  # نهاية ضبط الصلاحيات

    # --- [4/8] البناء الذكي حسب التغييرات لواجهة Streamlit ---
    Write-Host "`n[4/8] Checking Streamlit service..." -ForegroundColor Cyan  # إعلان بدء فحص واجهة Streamlit
    $uiState = Get-ContainerState -ServiceName "streamlit"  # فحص الحالة الحالية لحاوية الواجهة
    if ($ForceRebuild -or ($uiState -ne "running") -or ($curUiHash -ne $prevState.streamlit)) {  # إعادة بناء الواجهة عند التغيير أو التوقف
        Write-Host "  - Streamlit changed, stopped, or forced -> rebuilding & starting..." -ForegroundColor Yellow  # إشعار البناء
        [void](Invoke-DockerCompose -ComposeArgs @("up", "-d", "--build", "streamlit"))  # بناء وتشغيل الواجهة
    } elseif ($curEnvHash -ne $prevState.env) {  # إعادة إنشاء الواجهة عند تغير متغيرات البيئة (مثل ADMIN_API_KEY)
        Write-Host "  - .env/compose changed -> recreating streamlit..." -ForegroundColor Yellow  # إشعار إعادة الإنشاء
        [void](Invoke-DockerCompose -ComposeArgs @("up", "-d", "--force-recreate", "streamlit"))  # تطبيق البيئة الجديدة على الواجهة
    } else {  # تخطي إذا لم يتغير شيء
        Write-Host "  - streamlit : unchanged & running (skipped)" -ForegroundColor DarkGray  # طباعة حالة التخطي
    }  # نهاية فحص Streamlit

    # --- [5/8] التحقق من جاهزية الـ API وقواعد البيانات مع كشف الانهيار السريع (Fail-Fast) ---
    Write-Host "`n[5/8] Verifying API & Database readiness (timeout: ${ReadyTimeoutSec}s)..." -ForegroundColor Cyan  # إعلان بدء فحص الجاهزية
    $ready = $false  # مؤشر الوصول لحالة READY
    $maxPolls = [math]::Max(1, [int]($ReadyTimeoutSec / 2))  # حساب عدد محاولات الفحص كل ثانيتين
    for ($i = 1; $i -le $maxPolls; $i++) {  # حلقة فحص متكررة حتى الجاهزية أو انتهاء المهلة
        $liveApiState = Get-ContainerState -ServiceName "api"  # فحص حالة الحاوية نفسها لاكتشاف الانهيار فوراً
        if (($liveApiState -eq "exited") -or ($liveApiState -eq "dead")) {  # توقف فوري بدون إضاعة 120 ثانية إذا مات الكونتينر
            Write-Host "  - ERROR: API container crashed (state=$liveApiState). Last 35 log lines:" -ForegroundColor Red  # تنبيه الانهيار
            [void](Invoke-DockerCompose -ComposeArgs @("logs", "--tail=35", "api") -AllowFailure)  # عرض سبب الانهيار مباشرة
            throw "API container exited unexpectedly."  # إنهاء التنفيذ بخطأ واضح
        }  # نهاية فحص الانهيار المبكر
        try {  # استدعاء نقطة نهاية readiness للتأكد من اتصال Qdrant وPostgres وRedis
            $health = Invoke-RestMethod -Uri "http://127.0.0.1:8000/api/v1/health/ready" -TimeoutSec 3  # طلب HTTP خفيف
            if ($health.status -eq "ready") {  # التحقق من الجاهزية الكاملة
                $ready = $true  # تفعيل مؤشر الجاهزية
                Write-Host "  - Health: READY (Qdrant=$($health.dependencies.qdrant), Postgres=$($health.dependencies.postgres), Redis=$($health.dependencies.redis))" -ForegroundColor Green  # طباعة تفاصيل التبعيات
                break  # الخروج من حلقة الانتظار فوراً
            }  # نهاية فحص READY
        } catch {}  # تجاهل أخطاء الاتصال أثناء مرحلة إقلاع الموديلات
        if (($i % 5) -eq 0) { Write-Host "  - Still warming up models/services ($($i * 2)s / ${ReadyTimeoutSec}s)..." -ForegroundColor DarkGray }  # تحديث بصري كل 10 ثوانٍ لطمأنة المستخدم
        Start-Sleep -Seconds 2  # انتظار ثانيتين قبل المحاولة التالية
    }  # نهاية حلقة التحقق

    if (-not $ready) {  # في حال انتهاء المهلة بدون الوصول لحالة READY
        Write-Host "  - ERROR: API failed readiness check after ${ReadyTimeoutSec}s. Last 35 API log lines:" -ForegroundColor Red  # رسالة الفشل
        [void](Invoke-DockerCompose -ComposeArgs @("logs", "--tail=35", "api") -AllowFailure)  # طباعة آخر 35 سطراً للتشخيص
        throw "API readiness timeout."  # إيقاف السكريبت بدون تلويث .run_state.json
    }  # نهاية التحقق من الجاهزية

    # حفظ بصمات الحالة فقط بعد تأكيد نجاح البناء وجاهزية الـ API بنسبة 100%
    @{ api = $curApiHash; streamlit = $curUiHash; env = $curEnvHash; updated_at = (Get-Date -Format "o") } | ConvertTo-Json | Set-Content -Path $StateFile -Encoding UTF8  # تحديث آمن لملف الحالة بعد النجاح المؤكد

    # --- [6/8] تشغيل ترقيات قاعدة البيانات Alembic تلقائياً إن وُجدت ملفات Migrations ---
    Write-Host "`n[6/8] Checking PostgreSQL Alembic migrations..." -ForegroundColor Cyan  # إعلان فحص ترقيات قاعدة البيانات
    $migDir = "app/db/migrations/versions"  # مسار مجلد إصدارات Alembic القياسي في المشروع
    if ((Test-Path $migDir) -and (@(Get-ChildItem -Path $migDir -Filter "*.py" -File).Count -gt 0)) {  # التشغيل فقط إذا وُجدت ملفات Migration فعلية
        Write-Host "  - Applying Alembic migrations (upgrade head)..." -ForegroundColor Yellow  # إشعار تطبيق الترقيات
        [void](Invoke-DockerCompose -ComposeArgs @("exec", "-T", "api", "alembic", "upgrade", "head"))  # تنفيذ الترقية بوضع غير تفاعلي (-T)
        Write-Host "  - Migrations up to date." -ForegroundColor Green  # تأكيد التحديث
    } else {  # تخطي نظيف في حال الاعتماد على auto-create في الكود
        Write-Host "  - No Alembic migration scripts found (skipped)." -ForegroundColor DarkGray  # رسالة تخطي واضحة
    }  # نهاية فحص Alembic

    # --- [7/8] التغذية التلقائية لقاعدة معرفة النهدي إذا كانت Qdrant فارغة ---
    Write-Host "`n[7/8] Checking Qdrant Knowledge Base..." -ForegroundColor Cyan  # إعلان فحص حالة المتجهات في Qdrant
    if ($NoSeed) {  # احترام خيار المستخدم بتخطي التغذية التلقائية
        Write-Host "  - Auto-seeding skipped (-NoSeed)." -ForegroundColor DarkGray  # طباعة التخطي
    } else {  # فحص عدد المتجهات الحالية في Qdrant
        try {  # استعلام عن الإحصائيات
            $adminKeyStats = Get-EnvValue "ADMIN_API_KEY"; $statsHeaders = if (-not [string]::IsNullOrWhiteSpace($adminKeyStats)) { @{ "X-API-Key" = $adminKeyStats } } else { @{} }; $stats = Invoke-RestMethod -Uri "http://127.0.0.1:8000/api/v1/ingest/stats" -Headers $statsHeaders -TimeoutSec 5  # جلب عدد النقاط المفهرسة
            if ([int]$stats.points_count -eq 0) {  # تشغيل التغذية فقط إذا كانت المجموعة فارغة تماماً
                if (Test-Path "scripts/ingest_nahdi_kb.py") {  # الخيار الأول: تشغيل سكريبت التغذية المخصص إن وجد
                    Write-Host "  - Qdrant empty -> running scripts.ingest_nahdi_kb..." -ForegroundColor Yellow  # إشعار البدء
                    [void](Invoke-DockerCompose -ComposeArgs @("exec", "-T", "api", "python", "-m", "scripts.ingest_nahdi_kb"))  # تشغيل السكريبت داخل الكونتينر
                } elseif (Test-Path "data/nahdi_knowledge_base.json") {  # الخيار الثاني التلقائي: رفع ملف JSON الرسمي مباشرة عبر /ingest/file
                    Write-Host "  - Qdrant empty -> auto-ingesting data/nahdi_knowledge_base.json..." -ForegroundColor Yellow  # إشعار التغذية التلقائية
                    $adminKey = Get-EnvValue "ADMIN_API_KEY"  # قراءة مفتاح الإدارة إن كان مفعلاً لتمريره في الهيدر
                    $curlArgs = @("-fsS", "-X", "POST", "http://localhost:8000/api/v1/ingest/file", "-F", "file=@/app/data/nahdi_knowledge_base.json", "-F", "category=pharmacy", "-F", "language=bilingual")  # تجهيز أمر الرفع الداخلي
                    if (-not [string]::IsNullOrWhiteSpace($adminKey)) { $curlArgs += @("-H", "X-API-Key: $adminKey") }  # تمرير مفتاح الإدارة تلقائياً عند تفعيله
                    [void](Invoke-DockerCompose -ComposeArgs (@("exec", "-T", "api", "curl") + $curlArgs) -AllowFailure)  # تنفيذ الرفع داخل حاوية الـ API
                    $statsAfter = Invoke-RestMethod -Uri "http://127.0.0.1:8000/api/v1/ingest/stats" -Headers $statsHeaders -TimeoutSec 5  # التحقق من عدد المتجهات بعد التغذية
                    Write-Host "  - Seeded Qdrant vectors: $($statsAfter.points_count)" -ForegroundColor Green  # عرض العدد الجديد
                } else {  # تنبيه في حال عدم وجود ملف بيانات افتراضي
                    Write-Host "  - Qdrant is empty and no default seed file found." -ForegroundColor Yellow  # تنبيه غير قاتل
                }  # نهاية فروع التغذية
            } else {  # في حال وجود متجهات مفهرسة مسبقاً
                Write-Host "  - Qdrant vectors ready: $($stats.points_count)" -ForegroundColor Green  # تأكيد جاهزية قاعدة المعرفة
            }  # نهاية فحص الفراغ
        } catch {  # في حال تعذر فحص الإحصائيات
            Write-Host "  - Could not inspect/seed Qdrant stats: $($_.Exception.Message)" -ForegroundColor Yellow  # طباعة السبب بدون كسر الإقلاع
        }  # نهاية التقاط أخطاء الإحصائيات
    }  # نهاية مرحلة التغذية

    # --- [8/8] تشغيل نفق WhatsApp (ngrok) بذكاء مع دعم Dev Profile ---
    Write-Host "`n[8/8] Checking WhatsApp ngrok tunnel..." -ForegroundColor Cyan  # إعلان فحص نفق الواتساب
    $ngrokToken = Get-EnvValue "NGROK_AUTHTOKEN"  # قراءة توكن ngrok من ملف .env
    $hasNgrokService = (Select-String -Path "docker-compose.yml" -Pattern "^\s*ngrok:" -Quiet)  # التحقق من تعريف الخدمة في Compose
    $publicUrl = ""  # متغير لحفظ الرابط العام للنفق

    if ($Prod) {  # تعطيل ngrok تلقائياً في وضع الإنتاج (-Prod)
        Write-Host "  - Production mode (-Prod): ngrok disabled." -ForegroundColor DarkGray  # تأكيد عزل ngrok في الإنتاج
    } elseif ($hasNgrokService -and (-not [string]::IsNullOrWhiteSpace($ngrokToken))) {  # تشغيل ngrok في التطوير عند توفر التوكن
        if ((Get-ContainerState -ServiceName "ngrok" -WithDevProfile) -ne "running") {  # تشغيله مع --profile dev إذا لم يكن يعمل
            Write-Host "  - Starting ngrok container (dev profile)..." -ForegroundColor Yellow  # إشعار بدء النفق
            [void](Invoke-DockerCompose -ComposeArgs @("up", "-d", "ngrok") -WithDevProfile)  # تشغيل ngrok مع تفعيل dev profile لمنع خطأ no such service
        }  # نهاية فحص حالة ngrok
        for ($n = 1; $n -le 6; $n++) {  # استطلاع واجهة ngrok المحلية حتى 6 مرات بدل انتظار ثابت
            try {  # طلب قائمة الأنفاق النشطة
                $tunnels = Invoke-RestMethod -Uri "http://127.0.0.1:4040/api/tunnels" -TimeoutSec 2  # الاستعلام على المنفذ المحلي المغلق 127.0.0.1
                $httpsTunnel = ($tunnels.tunnels | Where-Object { $_.proto -eq "https" } | Select-Object -First 1)  # اختيار نفق HTTPS الآمن
                if ($httpsTunnel) { $publicUrl = [string]$httpsTunnel.public_url; break }  # حفظ الرابط والخروج فوراً
            } catch {}  # تجاهل الخطأ أثناء إقلاع ngrok
            Start-Sleep -Seconds 1  # انتظار ثانية واحدة بين المحاولات
        }  # نهاية حلقة استطلاع النفق
    } else {  # في حال عدم ضبط التوكن أو الخدمة
        Write-Host "  - ngrok service or NGROK_AUTHTOKEN not configured (skipped)." -ForegroundColor DarkGray  # تخطي نظيف
    }  # نهاية مرحلة ngrok

    # --- الملخص النهائي وروابط الوصول ---
    $TotalWatch.Stop()  # إيقاف المؤقت الكلي
    $elapsedSec = [math]::Round($TotalWatch.Elapsed.TotalSeconds, 1)  # حساب إجمالي الزمن بالثواني
    Write-Host "`n=== Nahdi Advanced RAG Ready in ${elapsedSec}s ===" -ForegroundColor Green  # إعلان نجاح الإقلاع الكامل وزمنه
    Write-Host "  Streamlit Console : http://localhost:8501"  # رابط لوحة التحكم والمحادثة
    Write-Host "  Swagger API Docs  : http://localhost:8000/docs"  # رابط توثيق الـ API التفاعلي
    Write-Host "  Health Check      : http://127.0.0.1:8000/api/v1/health/ready"  # رابط فحص جاهزية الخدمات
    Write-Host "  Qdrant Dashboard  : http://localhost:6333/dashboard"  # رابط لوحة Qdrant
    if ($publicUrl) { Write-Host "  WhatsApp Webhook  : $publicUrl/api/v1/whatsapp/webhook" -ForegroundColor Green }  # عرض رابط الـ Webhook عند توفره
    Write-Host ""  # سطر فارغ ختامي
} catch {  # التقاط أي خطأ حرج وطباعة رسالة نظيفة وكود خروج 1
    Write-Host "`nLAUNCH FAILED: $($_.Exception.Message)" -ForegroundColor Red  # عرض سبب التوقف بوضوح
    exit 1  # إنهاء السكريبت بكود فشل واضح لـ CI/CD
} finally {  # ضمان إعادة مجلد العمل الأصلي للمستخدم مهما كانت النتيجة
    Pop-Location  # العودة للمجلد الأصلي
}
