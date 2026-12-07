param(
  [Parameter(Mandatory)][ValidatePattern('^[0-9]+$')][string]$Room,
  [string]$Journal,
  [int]$OwnerPid,
  [switch]$Once,
  [switch]$Diagnose
)

$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName UIAutomationTypes, UIAutomationClient
Add-Type -AssemblyName System.Web
$element = [Windows.Automation.AutomationElement]
$scope = [Windows.Automation.TreeScope]::Descendants
$any = [Windows.Automation.Condition]::TrueCondition
$walker = [Windows.Automation.TreeWalker]::RawViewWalker
$documents = [Windows.Automation.PropertyCondition]::new($element::ControlTypeProperty,[Windows.Automation.ControlType]::Document)
$cartLabel = [Windows.Automation.PropertyCondition]::new($element::NameProperty,'全部商品')
$listCond = [Windows.Automation.PropertyCondition]::new($element::ControlTypeProperty,[Windows.Automation.ControlType]::List)
$listItemCond = [Windows.Automation.PropertyCondition]::new($element::ControlTypeProperty,[Windows.Automation.ControlType]::ListItem)
$windowClass = [Windows.Automation.PropertyCondition]::new($element::ClassNameProperty,'Chrome_WidgetWin_1')
$utf8 = [Text.UTF8Encoding]::new($false)
[Console]::OutputEncoding = $utf8

function Get-DocUrl($doc) {
  $pattern = $null
  if ($doc.TryGetCurrentPattern([Windows.Automation.ValuePattern]::Pattern,[ref]$pattern)) {
    $value = $pattern.Current.Value
    if ($value) { return $value }
  }
  # 背景标签页的 Document 常常读不到 ValuePattern；Name 有时候是标题，不一定是 URL。
  return ''
}

function Test-LiveUrl([string]$url) {
  $uri = $null
  if (![uri]::TryCreate($url,[UriKind]::Absolute,[ref]$uri) -or $uri.Scheme -ne 'https') { return $false }
  $query = [System.Web.HttpUtility]::ParseQueryString($uri.Query)
  $direct = $uri.Host -eq 'live.douyin.com' -and (
      $uri.AbsolutePath.Trim('/') -eq $Room -or
      $query['live_web_rid'] -eq $Room -or
      $query['web_rid'] -eq $Room)
  $search = $uri.Host -eq 'www.douyin.com' -and $uri.AbsolutePath -match '^/(jingxuan/)?search/' -and (
      $query['live_web_rid'] -eq $Room -or $query['web_rid'] -eq $Room)
  return ($direct -or $search)
}

function Read-CardFromDoc($doc) {
  # 旧版页面有"全部商品"面板
  $cart = $doc.FindFirst($scope,$cartLabel)
  if ($cart) {
    $region = $walker.GetParent($walker.GetParent($cart))
    if ($region) {
      $labels = @($region.FindAll($scope,$any) | ForEach-Object { $_.Current.Name } | Where-Object { $_ -and $_ -ne '全部商品' })
      $hit = Get-CardFromLabels $labels
      if ($hit) { return $hit }
    }
  }
  # 新版页面：商品区是一个 List，每个 ListItem 的 Name 里带序号/标题/货号/价格
  $lists = $doc.FindAll($scope,$listCond)
  foreach ($list in $lists) {
    $items = @($list.FindAll([Windows.Automation.TreeScope]::Children,$listItemCond))
    $priced = @($items | Where-Object { $_.Current.Name -match '[¥￥]' })
    if ($priced.Count -lt 1) { continue }
    $first = $priced[0]
    $labels = @($first.FindAll($scope,$any) | ForEach-Object { $_.Current.Name } | Where-Object { $_ })
    $labels += $first.Current.Name
    $hit = Get-CardFromLabels $labels
    if ($hit) {
      $m = [regex]::Match($first.Current.Name,'^(\d+)')
      if ($m.Success) { $hit.index = [int]$m.Groups[1].Value }
      return $hit
    }
  }
  return $null
}

function Get-CardFromLabels($labels) {
  $labels = @($labels | Where-Object { $_ -and $_.Trim() })
  if (!$labels.Count) { return $null }
  $joined = ($labels -join "`n")
  $skuMatch = [regex]::Match($joined,'(?i)(?<![a-z0-9])([a-z]{2,6}-[a-z0-9]*\d[a-z0-9-]*)\b')
  $priceMatch = [regex]::Match($joined,'(大促价|抢购价|到手价|价格)?\s*[¥￥]\s*([\d,]+(?:\.\d+)?)')
  $price = $null
  if ($priceMatch.Success) { $price = $priceMatch.Groups[2].Value }
  elseif (($p = [regex]::Match($joined,'[¥￥]\s*([\d,]+(?:\.\d+)?)')).Success) { $price = $p.Groups[1].Value }
  if (!$skuMatch.Success -and !$price) { return $null }
  $sku = if ($skuMatch.Success) { $skuMatch.Groups[1].Value.ToUpperInvariant() } else { '' }
  $candidates = @($labels | Where-Object { $_.Length -ge 8 -and $_ -match '[\p{L}]' -and $_ -notmatch '^[¥￥\d.,折券]+$' })
  $title = if ($candidates.Count) { ($candidates | Sort-Object Length -Descending | Select-Object -First 1).Trim() } else { '' }
  if ($title -and $sku -and $title.Contains($sku)) { $title = $title.Substring(0,$title.IndexOf($sku)).Trim() }
  if (!$price -and !$sku) { return $null }
  return @{ state='card'; title=$title; sku=$sku; price=$price }
}

function Get-LiveTabInfo($window) {
  # Edge 只把"当前激活标签"的内容暴露给 UI Automation；后台的直播间读不到 DOM，
  # 但标签页名字还能读到，用来告诉用户"在哪、为什么读不到"。
  $tabCond = [Windows.Automation.PropertyCondition]::new($element::ControlTypeProperty,[Windows.Automation.ControlType]::TabItem)
  $tabs = @($window.FindAll($scope,$tabCond))
  for ($i=0; $i -lt $tabs.Count; $i++) {
    if ($tabs[$i].Current.Name -match '抖音直播|直播间') {
      return @{ index = $i + 1; name = $tabs[$i].Current.Name }
    }
  }
  return $null
}

function Read-PinnedCard {
  $windows = $element::RootElement.FindAll([Windows.Automation.TreeScope]::Children,$windowClass)
  $browserIds = @(Get-Process msedge,chrome -ErrorAction SilentlyContinue | ForEach-Object Id)
  $titleHit = $null      # 标题像直播间、但 URL 读不到的窗口
  $sawLiveWindow = $false

  foreach ($window in $windows) {
    $pidOk = $window.Current.ProcessId -in $browserIds
    $title = $window.Current.Name
    $titleLive = $title -match '抖音直播|直播间'
    if (!$pidOk -and !$titleLive) { continue }
    if ($titleLive) { $sawLiveWindow = $true }

    foreach ($doc in $window.FindAll($scope,$documents)) {
      $url = Get-DocUrl $doc
      if (!$url -or !(Test-LiveUrl $url)) { continue }
      $card = Read-CardFromDoc $doc
      if ($card) { return $card }
      return @{ state='unavailable'; detail='直播页已打开，等待商品区域' }
    }

    # 兜底：URL 读不到（背景标签页常见），但窗口标题像直播间 → 在这个窗口里找"全部商品"面板
    if ($titleLive -and !$titleHit) {
      foreach ($doc in $window.FindAll($scope,$documents)) {
        $card = Read-CardFromDoc $doc
        if ($card) { return $card }
      }
      $titleHit = @{ state='unavailable'; detail='直播间标签页未激活（切到直播间标签即可采集）' }
    }
  }

  # 兜底诊断：直播间可能开在后台标签页里（浏览器不暴露后台页面的 DOM）
  foreach ($window in $windows) {
    if ($window.Current.ProcessId -notin $browserIds) { continue }
    $tab = Get-LiveTabInfo $window
    if ($tab) {
      return @{ state='unavailable'; detail=("直播间在第 " + $tab.index + " 个后台标签页，未激活；切到该标签或拖成独立窗口即可采集") }
    }
  }
  if ($titleHit) { return $titleHit }
  if ($sawLiveWindow) { return @{ state='unavailable'; detail='找到直播间窗口，但读不到商品面板' } }
  return @{ state='unavailable'; detail='请在一个独立的 Edge 窗口显示本直播间' }
}

if ($Diagnose) {
  $windows = $element::RootElement.FindAll([Windows.Automation.TreeScope]::Children,$windowClass)
  $browserIds = @(Get-Process msedge,chrome -ErrorAction SilentlyContinue | ForEach-Object Id)
  foreach ($window in $windows) {
    $items = @()
    foreach ($doc in $window.FindAll($scope,$documents)) { $items += (Get-DocUrl $doc) }
    [pscustomobject]@{
      pid   = $window.Current.ProcessId
      title = $window.Current.Name
      docs  = ($items -join ' || ')
    } | ConvertTo-Json -Compress
  }
  return
}

$previous = ''
$last = [datetimeoffset]::MinValue
do {
  try { $event = Read-PinnedCard } catch { $event = @{state='unavailable'; detail=('读取窗口失败：' + $_.Exception.Message)} }
  $now = [datetimeoffset]::Now
  $signature = @($event.state,$event.title,$event.price,$event.detail) -join '|'
  if ($signature -ne $previous -or ($now-$last).TotalSeconds -ge 9) {
    $event.at = $now.ToString('o')
    $line = $event | ConvertTo-Json -Compress
    if ($Journal) { [IO.File]::AppendAllText($Journal, $line + [Environment]::NewLine, $utf8) } else { [Console]::WriteLine($line) }
    $previous=$signature; $last=$now
  }
  if ($Once -or !$Journal) { break }
  Start-Sleep -Milliseconds 2100
} while (!(Test-Path -LiteralPath (Join-Path ([IO.Path]::GetDirectoryName($Journal)) 'cards.stop')) -and
         (!$OwnerPid -or (Get-Process -Id $OwnerPid -ErrorAction SilentlyContinue)))
