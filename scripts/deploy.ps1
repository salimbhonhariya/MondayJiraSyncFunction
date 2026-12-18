#Requires -Version 7.2
<#
.SYNOPSIS
    Tests the project, pushes it to GitHub, and deploys it to an Azure Function App
    (Python, Flex Consumption plan).

.DESCRIPTION
    1. Checks prerequisites: git, gh, az, python, func.
    2. Runs the pytest suite (skip with -SkipTests).
    3. Creates .gitignore if missing, initialises Git on branch main, commits.
    4. Creates the GitHub repository with gh (or reuses it) and pushes.
    5. Creates the resource group, storage account and function app if missing.
    6. Sets app settings (signing secret, callback URLs) and publishes the code.
    7. Calls the deployed monday.com webhook with a challenge as a smoke test.

    Safe to re-run: existing resources are reused, and nothing is committed when
    nothing changed.

    Secrets are never hardcoded. WEBHOOK_SIGNING_SECRET is read from the
    environment variable of the same name; if it's unset and the app doesn't have
    one yet, a random secret is generated and stored only as an app setting.

.EXAMPLE
    ./scripts/deploy.ps1 -AppName monday-jira-sync-48213

.EXAMPLE
    $env:WEBHOOK_SIGNING_SECRET = '<shared secret agreed with the receivers>'
    ./scripts/deploy.ps1 -AppName monday-jira-sync-48213 -Visibility public `
        -JiraCallbackUrl 'https://example.com/jira-hook' -MondayCallbackUrl 'https://example.com/monday-hook'
#>
[CmdletBinding()]
param(
    # Globally unique function app name; becomes https://<AppName>.azurewebsites.net
    [Parameter(Mandatory)]
    [ValidatePattern('^[a-zA-Z0-9][a-zA-Z0-9-]{1,58}[a-zA-Z0-9]$')]
    [string]$AppName,

    [string]$ResourceGroup = 'monday-jira-sync-rg',
    [string]$Location = 'eastus',

    # 3-24 lowercase letters/digits, globally unique. Derived from AppName when omitted.
    [ValidatePattern('^[a-z0-9]{3,24}$')]
    [string]$StorageAccount,

    [string]$PythonVersion = '3.13',

    # GitHub repository name. Defaults to the project folder name.
    [string]$GitHubRepo,
    [ValidateSet('private', 'public')]
    [string]$Visibility = 'private',
    [string]$CommitMessage = 'Update monday.com <-> Jira sync function',

    # Where outbound webhooks are sent. Leave empty to record them without sending.
    [string]$MondayCallbackUrl,
    [string]$JiraCallbackUrl,

    [switch]$DisableTestUi,
    [switch]$SkipTests,
    [switch]$SkipGitHub,
    [switch]$SkipAzure
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
# Native exit codes are checked explicitly by Invoke-Native / Get-NativeOutput.
$PSNativeCommandUseErrorActionPreference = $false

$ProjectRoot = Split-Path -Parent $PSScriptRoot
if (-not $GitHubRepo) { $GitHubRepo = Split-Path -Leaf $ProjectRoot }
if (-not $StorageAccount) {
    $clean = ($AppName.ToLowerInvariant() -replace '[^a-z0-9]', '')
    $StorageAccount = ('st' + $clean).Substring(0, [Math]::Min(24, 2 + $clean.Length))
}

function Write-Step([string]$Message) {
    Write-Host "`n==> $Message" -ForegroundColor Cyan
}

function Invoke-Native {
    <# Runs a command, streaming its output; throws if it fails. #>
    param(
        [Parameter(Mandatory)][string]$FilePath,
        [string[]]$ArgumentList = @(),
        [switch]$Sensitive  # don't echo arguments in the error message
    )
    & $FilePath @ArgumentList
    if ($LASTEXITCODE -ne 0) {
        $shown = if ($Sensitive) { '(arguments hidden)' } else { $ArgumentList -join ' ' }
        throw "Command failed (exit code $LASTEXITCODE): $FilePath $shown"
    }
}

function Get-NativeOutput {
    <# Runs a command and returns its trimmed standard output; throws if it fails. #>
    param(
        [Parameter(Mandatory)][string]$FilePath,
        [string[]]$ArgumentList = @()
    )
    $output = & $FilePath @ArgumentList
    if ($LASTEXITCODE -ne 0) {
        throw "Command failed (exit code $LASTEXITCODE): $FilePath $($ArgumentList -join ' ')"
    }
    return (($output | Out-String).Trim())
}

function Test-NativeSucceeds {
    <# True when the command exits with code 0. Output is discarded. #>
    param([Parameter(Mandatory)][string]$FilePath, [string[]]$ArgumentList = @())
    & $FilePath @ArgumentList *> $null
    return ($LASTEXITCODE -eq 0)
}

function Assert-Prerequisites {
    Write-Step 'Checking prerequisites'
    $tools = [ordered]@{
        git    = @('--version')
        python = @('--version')
    }
    if (-not $SkipGitHub) { $tools['gh'] = @('--version') }
    if (-not $SkipAzure) { $tools['az'] = @('version', '--output', 'none'); $tools['func'] = @('--version') }

    $missing = @()
    foreach ($tool in $tools.Keys) {
        # Get-Command alone isn't enough: Windows has a "python" shortcut that only opens the Store.
        if (-not (Get-Command $tool -ErrorAction SilentlyContinue) -or -not (Test-NativeSucceeds $tool $tools[$tool])) {
            $missing += $tool
        }
        else {
            Write-Host "  found $tool"
        }
    }
    if ($missing) {
        throw "Missing or not working: $($missing -join ', '). Install them and try again."
    }
}

function Invoke-Tests {
    if ($SkipTests) { Write-Step 'Skipping tests (-SkipTests)'; return }
    Write-Step 'Running tests'
    if (-not (Test-NativeSucceeds python @('-c', 'import pytest, azure.functions'))) {
        throw "pytest or azure-functions isn't installed. Run: python -m pip install -r requirements-dev.txt"
    }
    Invoke-Native python @('-m', 'pytest')
}

function Initialize-GitRepository {
    Write-Step 'Preparing Git repository'
    $gitignore = Join-Path $ProjectRoot '.gitignore'
    if (-not (Test-Path $gitignore)) {
        @(
            '__pycache__/', '*.py[cod]', '.venv/', 'venv/', '.pytest_cache/', '.python_packages/',
            '', '# Secrets - never commit', 'local.settings.json', '*.PublishSettings', '.env'
        ) | Set-Content -Path $gitignore -Encoding utf8
        Write-Host '  created .gitignore'
    }

    $isOwnRepo = $false
    if (Test-NativeSucceeds git @('rev-parse', '--is-inside-work-tree')) {
        $top = Get-NativeOutput git @('rev-parse', '--show-toplevel')
        $isOwnRepo = [IO.Path]::GetFullPath($top).TrimEnd('\', '/') -ieq [IO.Path]::GetFullPath($ProjectRoot).TrimEnd('\', '/')
    }
    if (-not $isOwnRepo) {
        Invoke-Native git @('init', '-b', 'main')
    }

    Invoke-Native git @('add', '-A')

    $staged = @((Get-NativeOutput git @('diff', '--cached', '--name-only')) -split "`r?`n" | Where-Object { $_ })
    $secretFiles = @($staged | Where-Object { $_ -match '(^|/)(local\.settings\.json|\.env)$|\.publishsettings$' })
    if ($secretFiles) {
        throw "Refusing to commit secret files: $($secretFiles -join ', '). Add them to .gitignore."
    }

    & git diff --cached --quiet
    switch ($LASTEXITCODE) {
        0 { Write-Host '  nothing new to commit' }
        1 { Invoke-Native git @('commit', '-m', $CommitMessage) }
        default { throw "git diff failed (exit code $LASTEXITCODE)." }
    }
}

function Publish-GitHubRepository {
    if ($SkipGitHub) { Write-Step 'Skipping GitHub (-SkipGitHub)'; return }
    Write-Step 'Pushing to GitHub'
    if (-not (Test-NativeSucceeds gh @('auth', 'status'))) {
        throw 'GitHub CLI is not logged in. Run: gh auth login'
    }
    $owner = Get-NativeOutput gh @('api', 'user', '--jq', '.login')
    $fullName = "$owner/$GitHubRepo"
    $remotes = @((Get-NativeOutput git @('remote')) -split "`r?`n" | Where-Object { $_ })

    if (Test-NativeSucceeds gh @('repo', 'view', $fullName, '--json', 'name')) {
        Write-Host "  repository $fullName exists"
        if ($remotes -notcontains 'origin') {
            Invoke-Native git @('remote', 'add', 'origin', "https://github.com/$fullName.git")
        }
        Invoke-Native git @('push', '-u', 'origin', 'HEAD')
    }
    else {
        if ($remotes -contains 'origin') {
            throw "Remote 'origin' already exists but $fullName was not found on GitHub. Check 'git remote -v'."
        }
        Invoke-Native gh @('repo', 'create', $fullName, "--$Visibility", '--source', $ProjectRoot, '--remote', 'origin', '--push')
    }
    Write-Host "  https://github.com/$fullName" -ForegroundColor Green
}

function Deploy-AzureFunctionApp {
    if ($SkipAzure) { Write-Step 'Skipping Azure (-SkipAzure)'; return }

    Write-Step 'Checking Azure login'
    if (-not (Test-NativeSucceeds az @('account', 'show', '--output', 'none'))) {
        throw 'Azure CLI is not logged in. Run: az login'
    }
    Write-Host "  subscription: $(Get-NativeOutput az @('account', 'show', '--query', 'name', '--output', 'tsv'))"

    $versions = Get-NativeOutput az @('functionapp', 'list-flexconsumption-runtimes', '--location', $Location,
        '--runtime', 'python', '--query', '[].version', '--output', 'tsv')
    if (($versions -split "`r?`n") -notcontains $PythonVersion) {
        throw "Python $PythonVersion isn't available on Flex Consumption in $Location. Available: $($versions -replace "`r?`n", ', ')"
    }

    Write-Step "Resource group $ResourceGroup"
    if ((Get-NativeOutput az @('group', 'exists', '--name', $ResourceGroup)) -eq 'true') {
        Write-Host '  exists'
    }
    else {
        Invoke-Native az @('group', 'create', '--name', $ResourceGroup, '--location', $Location, '--output', 'none')
        Write-Host '  created'
    }

    Write-Step "Storage account $StorageAccount"
    if (Test-NativeSucceeds az @('storage', 'account', 'show', '--name', $StorageAccount, '--resource-group', $ResourceGroup)) {
        Write-Host '  exists'
    }
    else {
        $available = Get-NativeOutput az @('storage', 'account', 'check-name', '--name', $StorageAccount, '--query', 'nameAvailable', '--output', 'tsv')
        if ($available -ne 'true') {
            throw "Storage account name '$StorageAccount' is taken. Pass a different -StorageAccount."
        }
        Invoke-Native az @('storage', 'account', 'create', '--name', $StorageAccount, '--resource-group', $ResourceGroup,
            '--location', $Location, '--sku', 'Standard_LRS', '--kind', 'StorageV2',
            '--allow-blob-public-access', 'false', '--min-tls-version', 'TLS1_2', '--output', 'none')
        Write-Host '  created'
    }

    Write-Step "Function app $AppName"
    if (Test-NativeSucceeds az @('functionapp', 'show', '--name', $AppName, '--resource-group', $ResourceGroup)) {
        Write-Host '  exists'
    }
    else {
        Invoke-Native az @('functionapp', 'create', '--name', $AppName, '--resource-group', $ResourceGroup,
            '--storage-account', $StorageAccount, '--flexconsumption-location', $Location,
            '--runtime', 'python', '--runtime-version', $PythonVersion, '--output', 'none')
        Write-Host '  created'
    }

    Write-Step 'App settings'
    $existing = Get-NativeOutput az @('functionapp', 'config', 'appsettings', 'list', '--name', $AppName,
        '--resource-group', $ResourceGroup, '--query', '[].name', '--output', 'tsv')
    $existingNames = @($existing -split "`r?`n" | ForEach-Object { $_.Trim() })

    $settings = [ordered]@{ ENABLE_TEST_UI = (-not $DisableTestUi).ToString().ToLowerInvariant() }
    if ($env:WEBHOOK_SIGNING_SECRET) {
        $settings['WEBHOOK_SIGNING_SECRET'] = $env:WEBHOOK_SIGNING_SECRET
        Write-Host '  WEBHOOK_SIGNING_SECRET: from environment variable (not shown)'
    }
    elseif ($existingNames -notcontains 'WEBHOOK_SIGNING_SECRET') {
        $bytes = [Security.Cryptography.RandomNumberGenerator]::GetBytes(32)
        $settings['WEBHOOK_SIGNING_SECRET'] = [Convert]::ToHexString($bytes).ToLowerInvariant()
        Write-Host '  WEBHOOK_SIGNING_SECRET: generated and stored as an app setting (not shown)'
    }
    else {
        Write-Host '  WEBHOOK_SIGNING_SECRET: keeping existing value'
    }
    if ($PSBoundParameters.ContainsKey('MondayCallbackUrl')) { $settings['MONDAY_CALLBACK_URL'] = $MondayCallbackUrl }
    if ($PSBoundParameters.ContainsKey('JiraCallbackUrl')) { $settings['JIRA_CALLBACK_URL'] = $JiraCallbackUrl }

    # Pass settings through a file so the secret isn't on the command line and
    # URLs containing '&' aren't mangled by the shell.
    $settingsFile = New-TemporaryFile
    try {
        $settings.GetEnumerator() |
            ForEach-Object { [ordered]@{ name = $_.Key; value = [string]$_.Value; slotSetting = $false } } |
            ConvertTo-Json -AsArray | Set-Content -Path $settingsFile -Encoding utf8
        Invoke-Native az @('functionapp', 'config', 'appsettings', 'set', '--name', $AppName,
            '--resource-group', $ResourceGroup, '--settings', "@$settingsFile", '--output', 'none') -Sensitive
    }
    finally {
        Remove-Item -Path $settingsFile -Force -ErrorAction SilentlyContinue
    }
    Write-Host "  set: $($settings.Keys -join ', ')"

    Write-Step 'Publishing code (remote build on Azure)'
    $localSettings = Join-Path $ProjectRoot 'local.settings.json'
    if (-not (Test-Path $localSettings)) {
        # Core Tools reads the worker runtime from this file.
        Copy-Item (Join-Path $ProjectRoot 'local.settings.example.json') $localSettings
    }
    Invoke-Native func @('azure', 'functionapp', 'publish', $AppName)

    Write-Step 'Smoke test'
    $key = Get-NativeOutput az @('functionapp', 'keys', 'list', '--name', $AppName, '--resource-group', $ResourceGroup,
        '--query', 'functionKeys.default', '--output', 'tsv')
    $baseUrl = "https://$AppName.azurewebsites.net/api"
    $ok = $false
    for ($attempt = 1; $attempt -le 6 -and -not $ok; $attempt++) {
        try {
            $reply = Invoke-RestMethod -Method Post -Uri "$baseUrl/monday/webhook" -Headers @{ 'x-functions-key' = $key } `
                -ContentType 'application/json' -Body '{"challenge":"deploy-smoke-test"}' -TimeoutSec 30
            $ok = ($reply.challenge -eq 'deploy-smoke-test')
        }
        catch {
            Start-Sleep -Seconds 10
        }
    }
    if (-not $ok) {
        throw "Deployed, but $baseUrl/monday/webhook did not answer the challenge. Check the function app's logs."
    }
    Write-Host '  monday.com webhook answered the challenge' -ForegroundColor Green

    Write-Host "`nDeployed. Endpoints (send the function key as ?code= or the x-functions-key header):"
    Write-Host "  POST $baseUrl/monday/webhook"
    Write-Host "  POST $baseUrl/jira/webhook"
    if (-not $DisableTestUi) { Write-Host "  GET  $baseUrl/test-ui?code=<key>" }
    Write-Host "Get the key with:"
    Write-Host "  az functionapp keys list --name $AppName --resource-group $ResourceGroup --query functionKeys.default --output tsv"
}

Push-Location $ProjectRoot
try {
    Assert-Prerequisites
    Invoke-Tests
    Initialize-GitRepository
    Publish-GitHubRepository
    Deploy-AzureFunctionApp
    Write-Host "`nDone." -ForegroundColor Green
}
finally {
    Pop-Location
}
