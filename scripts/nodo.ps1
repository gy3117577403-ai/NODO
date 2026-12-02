<#
NODO 开发环境脚本。只操作 Compose 项目 nodo-dev，不碰预览环境和其他项目。

用法（在仓库根目录）：
  powershell -ExecutionPolicy Bypass -File scripts\nodo.ps1 <命令> [参数]

命令：
  init            生成 .env 和 config/odoo.conf（已存在则不覆盖）
  build           构建 NODO 镜像
  up              启动开发环境
  stop            停止开发环境（保留数据）
  logs            查看 Odoo 日志（最近 200 行）
  clause-ocr-start [refresh] 启动或在空闲时重载本机 PaddleOCR
  init-db         创建开发库 nodo_dev 并安装标准应用（库已存在则拒绝）
  init-db -ColleagueTrial  首次安装完整试用版和脱敏样单
  check           只读核对开发库状态
  install <模块>  在 nodo_dev 中安装模块
  update <模块>   在 nodo_dev 中升级模块
  seed-users      为每个角色各建一个测试用户（只建缺少的），密码写入本地账号文件
  draw-start [refresh] 启动本机 CAD 计算进程；refresh 在空闲时重载工作进程
  draw-stop       在队列空闲时停止本机 NODO 的 CAD 计算进程
  seed-draw       在开发库准备 AE 单门、双门基础柜
  seed-sheet-cost 在开发库登记 AE-202 三条板料测试价
  seed-auxiliary-cost 在开发库登记 AE 柜辅材参考价
  seed-draw-catalog 在开发库登记待核对附件及预览
  seed-ae202-models 在开发库登记京能 AE-202 的附件和辅料模型
  seed-ae202-lock-trials 在开发库登记已生成的 AE-202 锁具试装快照
  seed-ae202-ms813-offset 在 800 mm 副本下登记锁舌进深 +1.0 mm 核对版
  seed-sale-assembly  在开发库准备 AE-202 销售选配与装配核对样单
  seed-jingneng-attachments 在开发库登记已准备的京能附件模型
  seed-supply-pilot  准备采购协作验收账号和采购资料
  init-staff-pilot  创建独立人员试点库 nodo_staff_pilot
  check-staff-pilot 核对试点库的人员来源、档案关系和界面版本
  update-staff-pilot 在人员试点库升级员工模块
  preview-staff-pilot <HTML>  核对架构图导入结果，回滚本次写入
  import-staff-pilot <HTML>  将架构图档案写入人员试点库
  test <模块>     在一次性测试库中安装模块并运行测试，结束后删除该测试库
  test nodo_mrp_draw -ColleagueTrial  从空库检查完整试用版安装和页面入口
  test nodo_contract -CustomerQuoteBrowser  验收隔离客户档案、同名选客和报价双向跳转
  test nodo_contract -CustomerSalesBrowser  验收客户筛选、成交、签约明细和撤单联动
  test nodo_contract -CrmOverview  核对客户管理与销售入口、报表、客户档案和报价联动
  test nodo_contract -QuoteIntake  核对商机报价归属、图纸上传和识图候选
  test nodo_contract_draw -SalesWorkbench  核对销售首页、待办权限与技术退回
  test nodo_contract_draw -SalesQuoteCost  核对报价核算清单、临时台数、权限和版本
  test nodo_contract_draw -SalesOrderLedger  核对订单台账、交接、历史报价和同版三维归档
  test nodo_contract -CustomerArchiveBrowser  验收客户档案、版本归并、签订件和筛选返回
  test nodo_contract_draw -CustomerArchiveHistoryBrowser  验收客户档案同版原图、报价对比和签订件预览
  test nodo_draw -DrawBrowser  附加独立夹具公司的附件库浏览器和出图验收
  test nodo_draw -DrawLayout <before|after>  附加附件库界面截图与选型验收
  test nodo_draw_cost -CoatingBrowser  附加隔离 AE-202 喷涂同屏浏览器验收
  test nodo_draw_cost -CoatingTemplateBrowser  同上，保留模板验收入口
  test nodo_draw_cost -AuxiliaryModelPriceBrowser  附加隔离 AE-202 辅料型号单价验收
  test nodo_draw_cost -AuxiliaryMaterialMenuBrowser  附加隔离辅料档案右键验收
  test nodo_draw_cost -AuxiliaryMountBrowser  附加隔离 AE-202 锁具挂载验收
  test nodo_draw_cost -AccessoryPriceBrowser  附加隔离附件价格库和装配入口验收
  test nodo_draw_cost -AccessoryQuoteBrowser  附加隔离 AE-202 附件取价与装配同步验收
  test nodo_draw_cost -JingnengAttachmentBrowser  附加隔离京能附件导入和预览验收
  test nodo_contract_draw -AEQuoteBrowser  单独运行隔离 AE-202 定价、批准、出件和转单验收
  test nodo_contract_draw -AEQuoteSummaryBrowser  单独运行隔离 AE-202 工作台核算汇总验收
  test nodo_contract_draw -AEQuoteFollowupBrowser  运行报价流程检查和隔离 AE-202 跟进验收
  test nodo_contract_draw -AEQuoteAgreementBrowser  运行报价流程检查和隔离 AE-202 合同、转单验收
  test nodo_contract_draw -AEOrderHandoffBrowser  运行报价与交接检查和隔离 AE-202 订单交接验收
  test nodo_contract_draw -AEOrderReleaseBrowser  运行隔离 AE-202 技术校核、V01／V02 放行和图包验收
  test nodo_supply_draw -AEOrderProcurementBrowser  运行隔离 AE-202 采购跟进、交接与改版补差验收
  test nodo_mrp_draw -AEOrderProductionBrowser  运行隔离 AE-202 实料齐套、工单锁版与换发验收
  shell           进入 nodo_dev 的 odoo shell
#>
param(
    [Parameter(Position = 0)][string]$Command = 'help',
    [Parameter(Position = 1)][string]$Module,
    [switch]$CustomerQuoteBrowser,
    [switch]$CustomerSalesBrowser,
    [switch]$CrmOverview,
    [switch]$QuoteIntake,
    [switch]$SalesWorkbench,
    [switch]$SalesQuoteCost,
    [switch]$SalesOrderLedger,
    [switch]$CustomerArchiveBrowser,
    [switch]$CustomerArchiveHistoryBrowser,
    [switch]$DrawBrowser,
    [ValidateSet('before', 'after')][string]$DrawLayout,
    [switch]$CoatingBrowser,
    [switch]$CoatingTemplateBrowser,
    [switch]$AuxiliaryModelPriceBrowser,
    [switch]$AuxiliaryMaterialMenuBrowser,
    [switch]$AuxiliaryMountBrowser,
    [switch]$AccessoryPriceBrowser,
    [switch]$AccessoryQuoteBrowser,
    [switch]$JingnengAttachmentBrowser,
    [switch]$AEQuoteBrowser,
    [switch]$AEQuoteSummaryBrowser,
    [switch]$AEQuoteFollowupBrowser,
    [switch]$AEQuoteAgreementBrowser,
    [switch]$AEOrderHandoffBrowser,
    [switch]$AEOrderReleaseBrowser,
    [switch]$AEOrderProcurementBrowser,
    [switch]$AEOrderProductionBrowser,
    [switch]$ColleagueTrial
)

$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$ComposeFile = Join-Path $Root 'docker-compose.yml'
$LocalComposeFile = Join-Path $Root 'config\compose.local.yml'
$EnvFile = Join-Path $Root '.env'
$ConfFile = Join-Path $Root 'config\odoo.conf'
$ConfTemplate = Join-Path $Root 'config\odoo.conf.example'
$AccountsFile = Join-Path $Root 'config\dev-accounts.local.md'
$DevDb = 'nodo_dev'
$StaffPilotDb = 'nodo_staff_pilot'
$StaffPilotAccountsFile = Join-Path $Root 'config\staff-pilot-accounts.local.md'
$OdooConf = '/etc/odoo/odoo.conf'
$StandardApps = @('contacts', 'crm', 'sale_management', 'purchase', 'stock', 'mrp', 'mail')
$ColleagueModules = @('nodo_base', 'nodo_base_purchase', 'nodo_base_sale', 'nodo_contract', 'nodo_contract_draw',
    'nodo_contract_stock', 'nodo_cost', 'nodo_draw', 'nodo_draw_cost', 'nodo_mrp_draw', 'nodo_navigation',
    'nodo_staff_discuss', 'nodo_staff_import', 'nodo_supply', 'nodo_supply_draw')
$Utf8NoBom = New-Object System.Text.UTF8Encoding($false)
$OutputEncoding = $Utf8NoBom

function New-Secret([int]$Bytes = 24) {
    $buf = New-Object byte[] $Bytes
    $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    $rng.GetBytes($buf)
    $rng.Dispose()
    return -join ($buf | ForEach-Object { $_.ToString('x2') })
}

function Invoke-Compose {
    $files = @('-f', $ComposeFile)
    if (Test-Path -LiteralPath $LocalComposeFile -PathType Leaf) {
        $files += @('-f', $LocalComposeFile)
    }
    & docker compose --project-directory $Root @files @args
    if ($LASTEXITCODE -ne 0) { throw "docker compose $($args -join ' ') 失败（退出码 $LASTEXITCODE）" }
}

function Assert-Initialized {
    if (-not (Test-Path -LiteralPath $EnvFile) -or -not (Test-Path -LiteralPath $ConfFile)) {
        throw '还没有生成 .env 或 config/odoo.conf，请先运行 init'
    }
}

function Test-DbExists([string]$Name) {
    $out = & docker compose --project-directory $Root -f $ComposeFile exec -T db psql -U odoo -d postgres -tAc "select 1 from pg_database where datname = '$Name'"
    if ($LASTEXITCODE -ne 0) { throw '无法查询数据库列表' }
    return (($out | Out-String).Trim() -eq '1')
}

function Assert-ModuleName([string]$Name) {
    if (-not $Name -or $Name -notmatch '^[a-z][a-z0-9_]*$') { throw "请提供模块技术名称，例如 nodo_base（收到：'$Name'）" }
}

function Invoke-OdooRun([string[]]$OdooArgs, [hashtable]$EnvVars = @{}, [string[]]$ContainerArgs = @()) {
    $envArgs = @()
    foreach ($k in $EnvVars.Keys) { $envArgs += @('-e', $k) }
    $old = @{}
    try {
        foreach ($k in $EnvVars.Keys) { $old[$k] = [Environment]::GetEnvironmentVariable($k); [Environment]::SetEnvironmentVariable($k, $EnvVars[$k]) }
        Invoke-Compose run --rm --no-deps @envArgs @ContainerArgs odoo @OdooArgs
    }
    finally {
        foreach ($k in $EnvVars.Keys) { [Environment]::SetEnvironmentVariable($k, $old[$k]) }
    }
}

function Invoke-OdooShellScript(
    [string]$ScriptName, [hashtable]$EnvVars = @{}, [string]$Database = $DevDb, [string[]]$ContainerArgs = @()
) {
    Invoke-OdooRun -EnvVars $EnvVars -ContainerArgs $ContainerArgs -OdooArgs @(
        'sh', '-c', "odoo shell -c $OdooConf -d $Database --log-level=warn < /mnt/nodo-scripts/$ScriptName"
    )
}

function Assert-StaffPilotExists {
    Assert-Initialized
    if (-not (Test-DbExists $StaffPilotDb)) { throw '请先运行 init-staff-pilot 准备独立试点库' }
}

function Invoke-ModuleUpgrade([string]$Database, [string]$Name) {
    Assert-ModuleName $Name
    Assert-Initialized
    Invoke-Compose stop odoo
    try {
        Invoke-Compose run --rm --no-deps odoo odoo -c $OdooConf -d $Database -u $Name --stop-after-init
    }
    finally {
        Invoke-Compose up -d --wait --wait-timeout 120 odoo
    }
}

function Clear-AEQuoteFixtures([string]$Database) {
    if ($Database -notmatch '^nodo_test_[0-9]{14}$') { throw '只清理本次 AE-202 验收量测副本。' }
    $exchange = (Resolve-Path -LiteralPath (Join-Path $Root '.nodo-draw/exchange')).Path
    $manifest = Join-Path $exchange "$Database-ae-quote-jobs.txt"
    if (-not (Test-Path -LiteralPath $manifest -PathType Leaf)) { return }
    foreach ($token in (Get-Content -LiteralPath $manifest | Where-Object { $_ })) {
        if ($token -notmatch '^[0-9a-f]{32}$') { throw '验收量测批次号无效。' }
        $target = Join-Path $exchange $token
        $folder = Get-Item -LiteralPath $target -ErrorAction SilentlyContinue
        if ($folder) {
            $resolved = (Resolve-Path -LiteralPath $target).Path
            if ($resolved -ne $target -or -not $folder.PSIsContainer -or
                ($folder.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
                throw '验收量测副本超出明确的清理范围。'
            }
            for ($attempt = 1; $attempt -le 5; $attempt++) {
                try {
                    Remove-Item -LiteralPath $resolved -Recurse -ErrorAction Stop
                    break
                } catch [IO.IOException] {
                    if ($attempt -eq 5) { throw }
                    Start-Sleep -Seconds 2
                }
            }
        }
    }
    Remove-Item -LiteralPath $manifest
}

function Invoke-StaffPilotRoster([string]$Path, [bool]$Commit) {
    Assert-Initialized
    if (-not $Path) { throw '请提供组织架构图 HTML 文件的路径' }
    $sourceFile = Get-Item -LiteralPath $Path
    if ($sourceFile.PSIsContainer -or $sourceFile.Extension -ne '.html') { throw '请选择架构图 HTML 文件' }
    if (-not (Test-DbExists $StaffPilotDb)) { throw '请先运行 init-staff-pilot 准备独立试点库' }
    $commitMode = if ($Commit) { '1' } else { '0' }
    Invoke-OdooShellScript 'import_staff_pilot.py' @{ NODO_STAFF_PILOT_COMMIT = $commitMode } $StaffPilotDb @(
        '--volume', "$($sourceFile.FullName):/mnt/nodo-roster.html:ro"
    )
}

switch ($Command) {
    'init' {
        if (Test-Path -LiteralPath $EnvFile) {
            Write-Host '.env 已存在，不覆盖'
        }
        else {
            $dbPassword = New-Secret
            $envText = "NODO_DB_PASSWORD=$dbPassword`nNODO_HTTP_PORT=8079`n"
            [IO.File]::WriteAllText($EnvFile, $envText, $Utf8NoBom)
            Write-Host '已生成 .env'
        }
        if (Test-Path -LiteralPath $ConfFile) {
            Write-Host 'config/odoo.conf 已存在，不覆盖'
        }
        else {
            $dbPassword = ((Get-Content -LiteralPath $EnvFile) | Where-Object { $_ -like 'NODO_DB_PASSWORD=*' }) -replace '^NODO_DB_PASSWORD=', ''
            if (-not $dbPassword) { throw '.env 里没有 NODO_DB_PASSWORD' }
            $conf = [IO.File]::ReadAllText($ConfTemplate, $Utf8NoBom)
            $conf = $conf.Replace('__MASTER_PASSWORD__', (New-Secret)).Replace('__DB_PASSWORD__', $dbPassword)
            [IO.File]::WriteAllText($ConfFile, $conf, $Utf8NoBom)
            Write-Host '已生成 config/odoo.conf'
        }
    }
    'build' { Assert-Initialized; Invoke-Compose build odoo }
    'up' {
        Assert-Initialized
        Invoke-Compose up -d --wait --wait-timeout 120
        $port = ((Get-Content -LiteralPath $EnvFile) | Where-Object { $_ -like 'NODO_HTTP_PORT=*' }) -replace '^NODO_HTTP_PORT=', ''
        Write-Host "NODO 开发环境已启动：http://127.0.0.1:$port"
    }
    'stop' { Invoke-Compose stop }
    'logs' { Invoke-Compose logs --tail 200 odoo }
    'init-db' {
        Assert-Initialized
        Invoke-Compose up -d --wait db
        if (Test-DbExists $DevDb) { throw "数据库 $DevDb 已存在。本命令不会覆盖或删除它。" }
        Invoke-Compose stop odoo
        Write-Host "创建 $DevDb（简体中文，国家中国，不加载演示数据）..."
        Invoke-Compose run --rm --no-deps odoo odoo db -c $OdooConf init $DevDb --language zh_CN --country CN --username admin@nodo.test
        $adminPassword = 'Nodo-' + (New-Secret 12)
        Write-Host '设置公司、语言、时区和管理员密码...'
        Invoke-OdooShellScript 'setup_dev_db.py' @{ NODO_ADMIN_PASSWORD = $adminPassword }
        $accounts = @"
# NODO 开发环境测试账号（本地文件，已被 git 忽略，不要提交或外发）

生成时间：$(Get-Date -Format 'yyyy-MM-dd HH:mm')

| 用途 | 数据库 | 账号 | 密码 |
|---|---|---|---|
| 管理员 | $DevDb | admin@nodo.test | $adminPassword |

"@
        [IO.File]::WriteAllText($AccountsFile, $accounts, $Utf8NoBom)
        Write-Host '管理员账号已写入 config/dev-accounts.local.md'
        $modules = if ($ColleagueTrial) { $StandardApps + $ColleagueModules } else { $StandardApps }
        Write-Host "安装应用：$($modules -join ', ') ..."
        Invoke-Compose run --rm --no-deps odoo odoo module install -c $OdooConf -d $DevDb @modules
        if ($ColleagueTrial) {
            & $PSCommandPath seed-users -ColleagueTrial
            Invoke-OdooShellScript 'seed_colleague_trial.py' @{ NODO_COLLEAGUE_TRIAL = '1' }
        }
        Invoke-Compose up -d --wait --wait-timeout 120 odoo
        Write-Host "开发库 $DevDb 已就绪"
    }
    'check' { Assert-Initialized; Invoke-OdooShellScript 'check_dev_db.py' }
    'install' {
        Assert-ModuleName $Module
        Assert-Initialized
        Invoke-Compose stop odoo
        Invoke-Compose run --rm --no-deps odoo odoo module install -c $OdooConf -d $DevDb $Module
        Invoke-Compose up -d --wait --wait-timeout 120 odoo
    }
    { $_ -in @('draw-start', 'draw-stop') } {
        $worker = Join-Path $Root 'scripts\draw\worker.py'
        $cadRoot = Join-Path $Root '.nodo-draw'
        if ($Command -eq 'draw-start' -and -not (Test-Path -LiteralPath (Join-Path $cadRoot 'engine-manifest.json'))) {
            throw '先用 scripts/draw/prepare.py 准备本机私有工程资源'
        }
        $heartbeat = Join-Path $cadRoot 'exchange\worker.json'
        $workerArg = '"' + $worker + '"'
        $running = @(Get-CimInstance Win32_Process -Filter "Name = 'python.exe'" | Where-Object { $_.CommandLine -and $_.CommandLine.EndsWith($workerArg, [StringComparison]::OrdinalIgnoreCase) })
        if (($Module -eq 'refresh' -or $Command -eq 'draw-stop') -and $running.Count) {
            $pending = Get-ChildItem -LiteralPath (Join-Path $cadRoot 'exchange') -Directory | Where-Object {
                $request = Join-Path $_.FullName 'request.json'
                $stateFile = Join-Path $_.FullName 'status.json'
                (Test-Path -LiteralPath $request) -and ((-not (Test-Path -LiteralPath $stateFile)) -or
                    ((Get-Content -LiteralPath $stateFile -Raw -Encoding UTF8 | ConvertFrom-Json).state -notin @('done','failed')))
            }
            if ($pending) { throw '仍有 CAD 任务在排队或计算，请等待队列空闲。' }
            $running | ForEach-Object { Stop-Process -Id $_.ProcessId -ErrorAction SilentlyContinue }
            $running | ForEach-Object { Wait-Process -Id $_.ProcessId -ErrorAction SilentlyContinue }
            $running = @()
        }
        if ($Command -eq 'draw-stop') {
            Write-Host '本机 NODO CAD 进程已停止'
            break
        }
        if ($running -and (Test-Path -LiteralPath $heartbeat) -and ((Get-Date).ToUniversalTime() - (Get-Item -LiteralPath $heartbeat).LastWriteTimeUtc).TotalSeconds -lt 20) {
            Write-Host 'CAD 服务已运行'
            break
        }
        $python = (Get-Command python -CommandType Application | Select-Object -First 1).Source
        Start-Process -FilePath $python -ArgumentList @('-u', ('"' + $worker + '"')) -WorkingDirectory $Root -WindowStyle Hidden -RedirectStandardError (Join-Path $cadRoot 'worker-error.log') -RedirectStandardOutput (Join-Path $cadRoot 'worker.log')
        Write-Host '已请求启动 CAD 服务'
    }
    'clause-ocr-start' {
        $ocrRoot = Join-Path $Root '.nodo-draw\clause-ocr'
        $python = Join-Path $ocrRoot 'venv\Scripts\python.exe'
        $worker = Join-Path $Root 'scripts\draw\clause_ocr_worker.py'
        foreach ($modelName in @('PP-OCRv5_mobile_det', 'PP-OCRv5_mobile_rec')) {
            if (-not (Test-Path -LiteralPath (Join-Path $ocrRoot "models\${modelName}_infer\inference.pdiparams"))) {
                throw '本机 PaddleOCR 模型未准备好。请按图纸选型手册准备识别模型。'
            }
        }
        if (-not (Test-Path -LiteralPath $python)) { throw '本机 PaddleOCR 环境未准备好。' }
        $workerArg = '"' + $worker + '"'
        $running = Get-CimInstance Win32_Process -Filter "Name = 'python.exe'" | Where-Object {
            $_.CommandLine -and $_.CommandLine.EndsWith($workerArg, [StringComparison]::OrdinalIgnoreCase)
        }
        if ($running -and $Module -eq 'refresh') {
            $exchange = Join-Path $Root '.nodo-draw\exchange\clause-ocr'
            $pending = Get-ChildItem -LiteralPath $exchange -Directory -Filter 'request-*' | Where-Object {
                $ready = Get-Item -LiteralPath (Join-Path $_.FullName 'ready') -ErrorAction SilentlyContinue
                $ready -and $ready.LastWriteTimeUtc -gt [DateTime]::UtcNow.AddSeconds(-24) -and
                    -not (Test-Path -LiteralPath (Join-Path $_.FullName 'result.json'))
            }
            if ($pending) { throw '图纸文字识别正在运行，请识别完成后再重载。' }
            Stop-Process -Id @($running.ProcessId) -ErrorAction SilentlyContinue
            $running = $null
        }
        if ($running) {
            Write-Host '本机图纸文字识别进程已运行'
            break
        }
        Start-Process -FilePath $python -ArgumentList @('-u', $workerArg) -WorkingDirectory $Root -WindowStyle Hidden `
            -RedirectStandardOutput (Join-Path $ocrRoot 'worker.log') -RedirectStandardError (Join-Path $ocrRoot 'worker-error.log')
        Write-Host '已请求启动本机图纸文字识别进程'
    }
    'seed-draw' { Assert-Initialized; Invoke-OdooShellScript 'seed_draw_boms.py' }
    'seed-sheet-cost' { Assert-Initialized; Invoke-OdooShellScript 'seed_sheet_cost.py' }
    'seed-auxiliary-cost' { Assert-Initialized; Invoke-OdooShellScript 'seed_auxiliary_cost.py' }
    'seed-draw-catalog' { Assert-Initialized; Invoke-OdooShellScript 'seed_draw_catalog.py' }
    'seed-ae202-models' { Assert-Initialized; Invoke-OdooShellScript 'seed_ae202_models.py' }
    'seed-ae202-lock-trials' { Assert-Initialized; Invoke-OdooShellScript 'seed_ae202_lock_trials.py' }
    'seed-sale-assembly' { Assert-Initialized; Invoke-OdooShellScript 'seed_sale_assembly.py' }
    'seed-ae202-ms813-offset' {
        Assert-Initialized
        Invoke-OdooShellScript 'seed_ae202_lock_trials.py' @{ NODO_AE202_TRIAL_REVISION = 'ms813-offset' }
    }
    'seed-jingneng-attachments' { Assert-Initialized; Invoke-OdooShellScript 'seed_jingneng_attachments.py' }
    'seed-users' {
        Assert-Initialized
        if (-not (Test-Path -LiteralPath $AccountsFile)) { throw '找不到 config/dev-accounts.local.md，请先运行 init-db' }
        $roleMode = if ($ColleagueTrial) { '1' } else { '0' }
        $out = Invoke-OdooShellScript 'seed_role_users.py' @{ NODO_COLLEAGUE_TRIAL = $roleMode }
        $created = @($out | Where-Object { $_ -like 'NODO_USER_CREATED *' })
        $out | Where-Object { $_ -like 'NODO_USER_EXISTS *' } | ForEach-Object { Write-Host ('已存在，未改动：' + ($_ -split ' ')[1]) }
        if ($created.Count -gt 0) {
            $rows = $created | ForEach-Object {
                $p = $_ -split ' '
                "| 角色：$($p[1]) | $DevDb | $($p[2]) | $($p[3]) |"
            }
            [IO.File]::AppendAllText($AccountsFile, (($rows -join "`n") + "`n"), $Utf8NoBom)
            $created | ForEach-Object { Write-Host ('已创建：' + ($_ -split ' ')[2]) }
            Write-Host '密码已写入 config/dev-accounts.local.md'
        }
    }
    'seed-supply-pilot' {
        Assert-Initialized
        if (-not (Test-Path -LiteralPath $AccountsFile)) { throw '找不到 config/dev-accounts.local.md，请先运行 init-db' }
        $pilotRoles = @('assistant', 'engineer', 'buyer', 'manager')
        $pilotPasswords = @{}
        foreach ($role in $pilotRoles) {
            $pilotPasswords["NODO_SUPPLY_$($role.ToUpperInvariant())_PASSWORD"] = 'Nodo-' + (New-Secret 12)
        }
        $out = Invoke-OdooShellScript 'seed_supply_pilot.py' $pilotPasswords
        foreach ($line in $out) {
            if ($line -like 'NODO_SUPPLY_USER_CREATED *') {
                $parts = $line -split ' ', 4
                $passwordKey = "NODO_SUPPLY_$($parts[1].ToUpperInvariant())_PASSWORD"
                $row = "| 采购协作：$($parts[3]) | $DevDb | $($parts[2]) | $($pilotPasswords[$passwordKey]) |"
                [IO.File]::AppendAllText($AccountsFile, "$row`n", $Utf8NoBom)
                Write-Host ('已创建：' + $parts[2])
            }
            else { Write-Host $line }
        }
        Write-Host '采购协作账号存放在 config/dev-accounts.local.md'
    }
    'init-staff-pilot' {
        Assert-Initialized
        if ((Test-DbExists $StaffPilotDb) -or (Test-Path -LiteralPath $StaffPilotAccountsFile)) {
            throw '人员试点库或本地凭据文件已存在，请先核对已有状态'
        }
        $staffPilotPassword = 'Nodo-' + (New-Secret 18)
        $initCommand = 'odoo db -c {0} init {1} --language zh_CN --country CN --username admin@nodo.test --password "$NODO_ADMIN_PASSWORD"' -f $OdooConf, $StaffPilotDb
        Invoke-OdooRun @('sh', '-c', $initCommand) @{ NODO_ADMIN_PASSWORD = $staffPilotPassword }
        $staffPilotAccounts = @"
# NODO 人员试点库账号

| 用途 | 数据库 | 账号 | 密码 |
|---|---|---|---|
| 管理员 | $StaffPilotDb | admin@nodo.test | $staffPilotPassword |

"@
        [IO.File]::WriteAllText($StaffPilotAccountsFile, $staffPilotAccounts, $Utf8NoBom)
        Invoke-OdooShellScript 'setup_dev_db.py' @{ NODO_ADMIN_PASSWORD = $staffPilotPassword } $StaffPilotDb
        Invoke-Compose run --rm --no-deps odoo odoo module install -c $OdooConf -d $StaffPilotDb nodo_staff_import nodo_supply
        Write-Host '人员试点库已就绪，凭据写入 config/staff-pilot-accounts.local.md'
    }
    'check-staff-pilot' {
        Assert-StaffPilotExists
        Invoke-OdooShellScript 'check_staff_pilot.py' @{} $StaffPilotDb
    }
    'update-staff-pilot' {
        Assert-StaffPilotExists
        Invoke-ModuleUpgrade $StaffPilotDb 'nodo_staff_import'
    }
    'preview-staff-pilot' { Invoke-StaffPilotRoster $Module $false }
    'import-staff-pilot' { Invoke-StaffPilotRoster $Module $true }
    'update' {
        Invoke-ModuleUpgrade $DevDb $Module
    }
    'test' {
        Assert-ModuleName $Module
        Assert-Initialized
        if ($CrmOverview -and $Module -ne 'nodo_contract') { throw '客户与销售总览检查适用于 nodo_contract。' }
        if ($QuoteIntake -and $Module -ne 'nodo_contract') { throw '商机报价与收图检查适用于 nodo_contract。' }
        if ($SalesWorkbench -and $Module -ne 'nodo_contract_draw') { throw '销售工作台检查适用于 nodo_contract_draw。' }
        if ($SalesQuoteCost -and $Module -ne 'nodo_contract_draw') { throw '报价核算清单检查适用于 nodo_contract_draw。' }
        if ($SalesOrderLedger -and $Module -ne 'nodo_contract_draw') { throw '销售订单台账检查适用于 nodo_contract_draw。' }
        if (($DrawBrowser -or $DrawLayout) -and $Module -ne 'nodo_draw') { throw '附件库浏览器验收仅适用于 nodo_draw。' }
        $customerModes = @($CustomerQuoteBrowser, $CustomerSalesBrowser, $CustomerArchiveBrowser,
                           $CustomerArchiveHistoryBrowser).Where({ $_ }).Count
        $customerBrowser = $customerModes -gt 0
        $customerModule = if ($CustomerArchiveHistoryBrowser) { 'nodo_contract_draw' } else { 'nodo_contract' }
        if ($customerBrowser -and $Module -ne $customerModule) { throw "当前客户管理浏览器验收适用于 $customerModule。" }
        if ($customerModes -gt 1) { throw '请单独运行各项客户管理浏览器验收。' }
        $coatingCheck = $CoatingBrowser -or $CoatingTemplateBrowser
        $auxiliaryModes = @($AuxiliaryModelPriceBrowser, $AuxiliaryMaterialMenuBrowser, $AuxiliaryMountBrowser).Where({ $_ }).Count
        $auxiliaryCheck = $auxiliaryModes -gt 0
        $accessoryModes = @($AccessoryPriceBrowser, $AccessoryQuoteBrowser, $JingnengAttachmentBrowser).Where({ $_ }).Count
        $accessoryCheck = $accessoryModes -gt 0
        $aeQuoteModes = @($AEQuoteBrowser, $AEQuoteSummaryBrowser, $AEQuoteFollowupBrowser, $AEQuoteAgreementBrowser,
                          $AEOrderHandoffBrowser, $AEOrderReleaseBrowser, $AEOrderProcurementBrowser, $AEOrderProductionBrowser).Where({ $_ }).Count
        $aeQuoteCheck = $aeQuoteModes -gt 0
        if ($ColleagueTrial -and ($Module -ne 'nodo_mrp_draw' -or $DrawBrowser -or $DrawLayout -or
                $coatingCheck -or $auxiliaryCheck -or $accessoryCheck -or $aeQuoteCheck)) {
            throw '请使用 test nodo_mrp_draw -ColleagueTrial 单独验证同事试用安装。'
        }
        $aeModule = if ($AEOrderProductionBrowser) { 'nodo_mrp_draw' } elseif ($AEOrderProcurementBrowser) { 'nodo_supply_draw' } else { 'nodo_contract_draw' }
        if ($aeQuoteCheck -and $Module -ne $aeModule) { throw "当前 AE-202 验收适用于 $aeModule。" }
        if ($aeQuoteModes -gt 1) { throw '请单独运行各项 AE-202 报价浏览器验收。' }
        if (($coatingCheck -or $auxiliaryCheck -or $accessoryCheck) -and $Module -ne 'nodo_draw_cost') { throw '成本浏览器验收仅适用于 nodo_draw_cost。' }
        if (($coatingCheck -and $auxiliaryCheck) -or ($auxiliaryModes -gt 1) -or
            ($accessoryCheck -and ($coatingCheck -or $auxiliaryCheck)) -or ($accessoryModes -gt 1)) {
            throw '请单独运行各项成本浏览器验收。'
        }
        Invoke-Compose up -d --wait db
        $testDb = 'nodo_test_' + (Get-Date -Format 'yyyyMMddHHmmss')
        Write-Host "在一次性测试库 $testDb 中测试 $Module ..."
        $code = 0
        try {
            & docker compose --project-directory $Root -f $ComposeFile run --rm --no-deps odoo odoo db -c $OdooConf init $testDb --language zh_CN --country CN
            if ($LASTEXITCODE -ne 0) { throw "创建测试库 $testDb 失败" }
            [string[]]$moduleCheck = if ($QuoteIntake) {
                $intakeTags = @(
                    'nodo/nodo_contract:TestQuoteOpportunity',
                    'nodo/nodo_contract:TestDrawingSelection.test_pdf_without_series_is_uploaded_before_manual_selection',
                    'nodo/nodo_contract:TestDrawingSelection.test_native_quote_pdf_frames_and_confirm_same_line',
                    'nodo/nodo_contract:TestDrawingSelection.test_missing_original_ocr_keeps_image_available_for_manual_selection'
                'nodo/nodo_contract:TestDrawingSelection.test_vision_page_uses_view_dimensions_and_reviewed_selection'
                'nodo/nodo_contract:TestDrawingSelection.test_vision_page_timeout_in_reread_keeps_first_candidates'
                'nodo/nodo_contract:TestDrawingSelection.test_openai_crop_recovers_height_and_preserves_plinth_review'
                'nodo/nodo_contract:TestDrawingSelection.test_openai_timeout_preserves_older_history_and_allows_retry'
                'nodo/nodo_contract:TestDrawingSelection.test_one_click_requires_openai_configuration'
                'nodo/nodo_contract:TestDrawingSelection.test_openai_ae_appearance_suggestions_require_explicit_adoption'
                'nodo/nodo_contract:TestDrawingSelection.test_openai_ae_appearance_keeps_uncertain_and_unsupported_options_as_evidence'
                'nodo/nodo_contract:TestDrawingSelection.test_vision_page_keeps_partial_readings_and_retries_document_details'
                'nodo/nodo_contract:TestDrawingSelection.test_drawing_technical_notes_keep_source_and_old_pdf'
                'nodo/nodo_contract:TestDrawingSelection.test_drawing_technical_notes_retain_crop_when_ocr_unavailable'
                'nodo/nodo_contract:TestDrawingSelection.test_drawing_field_capture_color_and_part_scope'
                'nodo/nodo_contract:TestDrawingSelection.test_drawing_field_accessory_match_and_history'
                'nodo/nodo_contract:TestDrawingSelection.test_drawing_technical_note_delete_and_restore'
                'nodo/nodo_contract:TestDrawingSelection.test_archived_pdf_sources_and_deleted_clause_protection'
                'nodo/nodo_contract:TestDrawingSelection.test_automatic_drawing_scan_preserves_part_scope_and_literal_quantity'
                'nodo/nodo_contract:TestDrawingSelection.test_selection_form_keeps_review_panes_and_sales_actions'
                )
                '--test-tags', ($intakeTags -join ','), '--log-level=test'
            } elseif ($SalesWorkbench) {
                '--test-tags', 'nodo/nodo_contract:TestSalesWorkbench,nodo/nodo_contract:TestCrmOverview.test_customer_and_sales_menus,nodo/nodo_contract_draw:TestOrderHandoff.test_frozen_v2_handoff_rejects_wrong_drawing_and_recovers', '--log-level=test'
            } elseif ($SalesQuoteCost) {
                $saleCostTags = @(
                    'nodo/nodo_contract_draw:TestSaleAssembly.test_sales_quote_cost_access_and_unselected_rows',
                    'nodo/nodo_contract_draw:TestSaleAssembly.test_sales_quote_cost_previews_quantity_and_keeps_saved_versions',
                    'nodo/nodo_contract_draw:TestSaleAssembly.test_independent_design_saves_internal_versions_by_cabinet',
                    'nodo/nodo_contract_draw:TestSaleAssembly.test_workbench_uses_the_same_sale_version_and_freezes_review_basis',
                    'nodo/nodo_contract_draw:TestSaleAssembly.test_labor_estimate_and_reference_keep_sale_and_workbench_in_sync',
                    'nodo/nodo_contract_draw:TestSaleAssembly.test_legacy_labor_snapshot_remains_readable_for_existing_trial',
                    'nodo/nodo_contract_draw:TestSaleAssembly.test_existing_calculate_accepts_ae_local_costs_and_freezes_approved_quote',
                    'nodo/nodo_contract_draw:TestSaleAssembly.test_quote_workbench_prepares_single_drawing_once_with_missing_ja_price_source',
                    'nodo/nodo_contract_draw:TestSaleAssembly.test_quote_workbench_scope_and_revision_keeps_jobs_separate',
                    'nodo/nodo_contract_draw:TestSaleAssembly.test_quote_engineering_same_batch_flats_review_return_and_revision',
                    'nodo/nodo_contract_draw:TestSaleAssembly.test_quote_engineering_pins_approved_auxiliary_revision_and_mounts',
                    'nodo/nodo_contract_draw:TestSaleAssembly.test_ae_drawing_selection_preserves_optional_rows_and_body_height',
                    'nodo/nodo_contract_draw:TestSaleAssembly.test_ae_standard_removal_reopens_and_follows_matched_lock_and_material',
                    'nodo/nodo_contract_draw:TestSaleAssembly.test_ae_standard_group_removal_keeps_cost_mounts_and_bom_in_sync',
                    'nodo/nodo_contract_draw:TestSaleAssembly.test_ae_picker_previews_match_purchase_spec_and_auxiliary_variant'
                )
                '--test-tags', ($saleCostTags -join ','), '--log-level=test'
            } elseif ($SalesOrderLedger) {
                $ledgerTags = @(
                    'nodo/nodo_contract:TestOrderLedger',
                    'nodo/nodo_contract:TestSalesWorkbench.test_quote_management_preserves_scope_and_standard_order_entry',
                    'nodo/nodo_contract_draw:TestOrderHandoff.test_order_ledger_counts_handoff_blockers_and_keeps_archive_source',
                    'nodo/nodo_contract_draw:TestCustomerArchiveHistory'
                    'nodo/nodo_contract_draw:TestQuoteModelArchive'
                )
                '--test-tags', ($ledgerTags -join ','), '--log-level=test'
            } elseif ($CustomerArchiveHistoryBrowser) {
                '--test-tags', '/nodo_contract:TestCustomerArchive,/nodo_contract:TestCustomerQuoteLink,/nodo_contract_draw:TestCustomerArchiveHistory', '--log-level=test'
            } elseif ($CrmOverview) {
                '--test-tags', '/nodo_contract:TestCrmOverview,/nodo_contract:TestCustomerSales,/nodo_contract:TestCustomerArchive,/nodo_contract:TestCustomerQuoteLink', '--log-level=test'
            } elseif ($CustomerArchiveBrowser) {
                '--test-tags', '/nodo_contract:TestCustomerArchive,/nodo_contract:TestCustomerSales,/nodo_contract:TestCustomerQuoteLink', '--log-level=test'
            } elseif ($CustomerSalesBrowser) {
                '--test-tags', '/nodo_contract:TestCustomerSales,/nodo_contract:TestCustomerQuoteLink', '--log-level=test'
            } elseif ($CustomerQuoteBrowser) {
                '--test-tags', '/nodo_contract:TestCustomerQuoteLink,/nodo_contract:TestContract', '--log-level=test'
            } elseif ($ColleagueTrial -or $AEOrderProductionBrowser) {
                '--test-tags', '/nodo_mrp_draw:TestProductionHandoff', '--log-level=test'
            } elseif ($AEOrderProcurementBrowser) {
                '--test-tags', '/nodo_supply_draw:TestEngineeringPurchase', '--log-level=test'
            } elseif ($AEOrderHandoffBrowser -or $AEOrderReleaseBrowser) {
                '--test-tags', '/nodo_contract:TestContract,/nodo_contract_draw:TestOrderHandoff', '--log-level=test'
            } elseif ($AEQuoteFollowupBrowser -or $AEQuoteAgreementBrowser) {
                '--test-tags', '/nodo_contract:TestContract', '--log-level=test'
            } elseif ($aeQuoteCheck) { '--log-level=warn' } else { '--test-tags', "/$Module", '--log-level=test' }
            $moduleInstall = if ($SalesWorkbench) { "$Module,nodo_navigation" }
                elseif ($customerBrowser) { "$customerModule,nodo_navigation" }
                elseif ($ColleagueTrial) { ($StandardApps + $ColleagueModules) -join ',' } else { $Module }
            & docker compose --project-directory $Root -f $ComposeFile run --rm --no-deps odoo odoo -c $OdooConf -d $testDb -i $moduleInstall --stop-after-init @moduleCheck
            $code = $LASTEXITCODE
            if ($customerBrowser -and $code -eq 0) {
                $customerPassword = New-Secret
                $seedFile = if ($CustomerQuoteBrowser) { 'seed_customer_browser.py' } else { 'seed_customer_sales_browser.py' }
                $verifyFile = if ($CustomerArchiveHistoryBrowser) { 'verify_customer_archive_history.cjs' }
                    elseif ($CustomerArchiveBrowser) { 'verify_customer_archive.cjs' }
                    elseif ($CustomerSalesBrowser) { 'verify_customer_sales.cjs' } else { 'verify_customer_quote.cjs' }
                $seedValues = @{ NODO_CUSTOMER_BROWSER_PASSWORD = $customerPassword }
                if ($CustomerArchiveBrowser -or $CustomerArchiveHistoryBrowser) { $seedValues.NODO_CUSTOMER_BROWSER_ARCHIVE = '1' }
                if ($CustomerArchiveHistoryBrowser) { $seedValues.NODO_CUSTOMER_BROWSER_HISTORY = '1' }
                Invoke-OdooShellScript $seedFile $seedValues $testDb
                $customerTestServer = "$testDb-customer"
                Invoke-Compose run --detach --rm --no-deps --name $customerTestServer --publish '127.0.0.1::8069' `
                    odoo odoo -c $OdooConf -d $testDb --db-filter "^$testDb`$" --log-level=warn
                try {
                    $customerAddress = (& docker port $customerTestServer '8069/tcp' | Out-String).Trim()
                    if ($LASTEXITCODE -ne 0 -or $customerAddress -notmatch '^127\.0\.0\.1:\d+$') {
                        throw '隔离客户验收服务未分配本机端口。'
                    }
                    $env:NODO_CUSTOMER_BROWSER_DB = $testDb
                    $env:NODO_CUSTOMER_BROWSER_PASSWORD = $customerPassword
                    $env:NODO_CUSTOMER_BROWSER_URL = "http://$customerAddress"
                    & node (Join-Path $Root "scripts/draw/$verifyFile")
                    $code = $LASTEXITCODE
                    if ($CustomerSalesBrowser -and $code -eq 0) {
                        Invoke-OdooShellScript $seedFile @{ NODO_CUSTOMER_BROWSER_CANCEL = '1' } $testDb
                        & node (Join-Path $Root "scripts/draw/$verifyFile") --cancelled
                        $code = $LASTEXITCODE
                    }
                    if ($code -ne 0) { & docker logs --tail 20 $customerTestServer }
                } finally {
                    foreach ($key in @('NODO_CUSTOMER_BROWSER_DB', 'NODO_CUSTOMER_BROWSER_PASSWORD', 'NODO_CUSTOMER_BROWSER_URL')) {
                        [Environment]::SetEnvironmentVariable($key, $null)
                    }
                    & docker stop $customerTestServer | Out-Null
                }
            }
            if ($ColleagueTrial -and $code -eq 0) {
                $adminPassword = New-Secret
                Invoke-OdooShellScript 'setup_dev_db.py' @{ NODO_ADMIN_PASSWORD = $adminPassword } $testDb
                $roles = Invoke-OdooShellScript 'seed_role_users.py' @{ NODO_COLLEAGUE_TRIAL = '1' } $testDb
                $sales = @($roles | Where-Object { $_ -like 'NODO_USER_CREATED * sales@nodo.test *' })
                if ($sales.Count -ne 1) { throw '没有生成隔离销售账号。' }
                Invoke-OdooShellScript 'seed_colleague_trial.py' @{ NODO_COLLEAGUE_TRIAL = '1' } $testDb
                try {
                    $env:NODO_DRAW_BROWSER_DB = $testDb
                    $env:NODO_TRIAL_ADMIN_PASSWORD = $adminPassword
                    $env:NODO_TRIAL_SALES_PASSWORD = ($sales[0] -split ' ')[-1]
                    $env:NODO_TRIAL_EXPECTED_MODULES = $ColleagueModules -join ','
                    & node (Join-Path $Root 'scripts/draw/verify_colleague_trial.cjs')
                    $code = $LASTEXITCODE
                } finally {
                    foreach ($key in @('NODO_DRAW_BROWSER_DB', 'NODO_TRIAL_ADMIN_PASSWORD', 'NODO_TRIAL_SALES_PASSWORD', 'NODO_TRIAL_EXPECTED_MODULES')) {
                        [Environment]::SetEnvironmentVariable($key, $null)
                    }
                }
            }
            if (($DrawBrowser -or $DrawLayout -or $coatingCheck -or $auxiliaryCheck -or $accessoryCheck -or $aeQuoteCheck) -and $code -eq 0) {
                $browserPassword = New-Secret
                $seedScript, $verifyScript = if ($AEQuoteFollowupBrowser -or $AEQuoteAgreementBrowser -or $AEOrderHandoffBrowser -or
                                                   $AEOrderReleaseBrowser -or $AEOrderProcurementBrowser -or $AEOrderProductionBrowser) {
                    'seed_ae_quote_browser.py', 'verify_ae_quote_followup.cjs'
                } elseif ($AEQuoteSummaryBrowser) {
                    'seed_ae_quote_browser.py', 'verify_ae_quote_summary.cjs'
                } elseif ($AEQuoteBrowser) {
                    'seed_ae_quote_browser.py', 'verify_ae_quote.cjs'
                } elseif ($JingnengAttachmentBrowser) {
                    'seed_jingneng_attachment_browser.py', 'verify_jingneng_attachments.cjs'
                } elseif ($AccessoryQuoteBrowser) {
                    'seed_accessory_quote_browser.py', 'verify_accessory_quote.cjs'
                } elseif ($AccessoryPriceBrowser) {
                    'seed_accessory_price_browser.py', 'verify_accessory_prices.cjs'
                } elseif ($AuxiliaryMaterialMenuBrowser) {
                    'seed_auxiliary_model_price_browser.py', 'verify_auxiliary_material_menu.cjs'
                } elseif ($AuxiliaryMountBrowser) {
                    'seed_auxiliary_model_price_browser.py', 'verify_auxiliary_mount.cjs'
                } elseif ($AuxiliaryModelPriceBrowser) {
                    'seed_auxiliary_model_price_browser.py', 'verify_auxiliary_model_prices.cjs'
                } elseif ($coatingCheck) {
                    'seed_coating_browser.py', 'verify_coating.cjs'
                } else {
                    'seed_draw_browser.py', 'verify_accessory_library.cjs'
                }
                Invoke-OdooShellScript $seedScript @{
                    NODO_DRAW_BROWSER_PASSWORD = $browserPassword
                    NODO_DRAW_BROWSER_LAYOUT = $DrawLayout
                    NODO_DRAW_BROWSER_QUOTE_SUMMARY = [string][int][bool]$AEQuoteSummaryBrowser
                    NODO_DRAW_BROWSER_QUOTE_FOLLOWUP = [string][int][bool]($AEQuoteFollowupBrowser -or $AEQuoteAgreementBrowser -or
                        $AEOrderHandoffBrowser -or $AEOrderReleaseBrowser -or $AEOrderProcurementBrowser -or $AEOrderProductionBrowser)
                    NODO_DRAW_BROWSER_ORDER_HANDOFF = [string][int][bool]($AEOrderHandoffBrowser -or $AEOrderReleaseBrowser -or
                        $AEOrderProcurementBrowser -or $AEOrderProductionBrowser)
                    NODO_DRAW_BROWSER_ORDER_RELEASE = [string][int][bool]($AEOrderReleaseBrowser -or $AEOrderProcurementBrowser -or $AEOrderProductionBrowser)
                    NODO_DRAW_BROWSER_ORDER_PROCUREMENT = [string][int][bool]($AEOrderProcurementBrowser -or $AEOrderProductionBrowser)
                    NODO_DRAW_BROWSER_ORDER_PRODUCTION = [string][int][bool]$AEOrderProductionBrowser
                } $testDb
                try {
                    $env:NODO_DRAW_BROWSER_DB = $testDb
                    $env:NODO_DRAW_BROWSER_PASSWORD = $browserPassword
                    $browserArg = if ($AEOrderProductionBrowser) { '--production' }
                        elseif ($AEOrderProcurementBrowser) { '--procurement' } elseif ($AEOrderReleaseBrowser) { '--release' }
                        elseif ($AEOrderHandoffBrowser) { '--handoff' } elseif ($AEQuoteAgreementBrowser) { '--agreement' } else { $DrawLayout }
                    & node (Join-Path $Root ('scripts/draw/' + $verifyScript)) $browserArg
                    $code = $LASTEXITCODE
                }
                finally {
                    [Environment]::SetEnvironmentVariable('NODO_DRAW_BROWSER_DB', $null)
                    [Environment]::SetEnvironmentVariable('NODO_DRAW_BROWSER_PASSWORD', $null)
                }
            }
        }
        finally {
            Write-Host "删除一次性测试库 $testDb ..."
            & docker compose --project-directory $Root -f $ComposeFile run --rm --no-deps odoo odoo db -c $OdooConf drop $testDb
            if ($aeQuoteCheck -or $ColleagueTrial) { Clear-AEQuoteFixtures $testDb }
        }
        if ($code -ne 0) { throw "测试失败（退出码 $code）" }
        Write-Host '测试通过'
    }
    'shell' { Assert-Initialized; Invoke-Compose exec odoo odoo shell -c $OdooConf -d $DevDb }
    default {
        Get-Content -LiteralPath $PSCommandPath -Encoding UTF8 | Select-Object -Skip 1 -First 25
    }
}
