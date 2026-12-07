# Phase 61: fake Windows Image Acquisition objects, so udp/scanner.py's real PowerShell script can be run in the tests
# (Windows PowerShell 5.1 or PowerShell 7, also on Linux). The test puts this file in front of the script.
# UDP_FAKE_PAGES: how many sheets the feeder holds; UDP_FAKE_DPIS: the resolutions offered ("list:75,150,300,600,1200"
# or "range:75,1200,1"); UDP_FAKE_ITEMS: "0" = the scan window is cancelled, "fail" = it can't be used.
class FakeProp {
    $Value; [int]$SubType = 0; $SubTypeValues = @(); $SubTypeMin = 0; $SubTypeMax = 0; $SubTypeStep = 1
    FakeProp($v) { $this.Value = $v }
}
class FakeProps {
    [hashtable]$p = @{}
    [object] Item($id) {
        $k = "$id"
        if (-not $this.p.ContainsKey($k)) { throw "no such property $k" }
        return $this.p[$k]
    }
}
class FakeImg {
    $FileExtension = "png"; $HorizontalResolution = 0
    SaveFile([string]$path) { Set-Content -Path $path -Value "fake picture" }
}
class FakeItem {
    $Properties; [int]$Left = 1
    [object] Transfer($fmt) {
        if ($this.Left -le 0) { throw [System.Runtime.InteropServices.COMException]::new("feeder empty", -2145320957) }
        $this.Left--
        $i = [FakeImg]::new()
        $i.HorizontalResolution = $this.Properties.Item("6147").Value
        [Console]::Out.WriteLine("FAKE`tTRANSFER " + $this.Properties.Item("6147").Value + " " + $this.Properties.Item("6151").Value + "x" + $this.Properties.Item("6152").Value)
        return $i
    }
}
class FakeList {
    $List
    FakeList($l) { $this.List = $l }
    [object] Item([int]$n) { return $this.List[$n - 1] }
    [int] get_Count() { return $this.List.Count }
}
class FakeDev { $Properties; $Items; $DeviceID = "{FAKE}\0000" }
class FakeInfo {
    $Type = 1; $DeviceID = "{FAKE}\0000"; $Properties; $Dev
    [object] Connect() { return $this.Dev }
}
class FakeDialog {
    $Dev
    [object] ShowSelectDevice($a, $b, $c) { return $this.Dev }
    [object] ShowSelectItems($dev, $intent, $bias, $single, $ui, $cancelErr) {
        if ("$env:UDP_FAKE_ITEMS" -eq "fail") { throw "the driver can't do this" }
        if ("$env:UDP_FAKE_ITEMS" -eq "0") { return $null }
        $it = $this.Dev.Items.Item(1)
        $it.Properties.p["6147"].Value = 150; $it.Properties.p["6148"].Value = 150      # the window's own choice
        $it.Properties.p["6151"].Value = 600; $it.Properties.p["6152"].Value = 900      # an area drawn in it
        return [FakeList]::new(@($it))
    }
    [object] ShowAcquireImage($a, $b, $c, $d, $e, $f, $g) {
        $i = [FakeImg]::new(); $i.HorizontalResolution = 200; return $i
    }
}
function MakeFakeDevice() {
    $ip = [FakeProps]::new()
    foreach ($k in @("6146", "6148", "6149", "6150", "4104")) { $ip.p[$k] = [FakeProp]::new(0) }
    $dp = [FakeProp]::new(300)
    $spec = "$env:UDP_FAKE_DPIS"
    if (-not $spec) { $spec = "list:75,150,300,600,1200" }
    $kind, $vals = $spec.Split(":")
    $nums = @($vals.Split(",") | ForEach-Object { [int]$_ })
    if ($kind -eq "list") { $dp.SubType = 2; $dp.SubTypeValues = $nums }
    else { $dp.SubType = 1; $dp.SubTypeMin = $nums[0]; $dp.SubTypeMax = $nums[1]; $dp.SubTypeStep = $nums[2] }
    $ip.p["6147"] = $dp
    $w = [FakeProp]::new(2550); $w.SubTypeMax = 2550 * 4; $ip.p["6151"] = $w       # 8.5 in at the scanner's top
    $h = [FakeProp]::new(3508); $h.SubTypeMax = 3508 * 4; $ip.p["6152"] = $h
    $item = [FakeItem]::new(); $item.Properties = $ip
    $n = "$env:UDP_FAKE_PAGES"; if ($n) { $item.Left = [int]$n }
    $dev = [FakeDev]::new(); $dev.Properties = [FakeProps]::new()
    foreach ($k in @("3088", "3096")) { $dev.Properties.p[$k] = [FakeProp]::new(0) }
    if ("$env:UDP_FAKE_NOBED" -ne "1") {
        $dev.Properties.p["3074"] = [FakeProp]::new(8500); $dev.Properties.p["3075"] = [FakeProp]::new(11690)   # A4-ish glass
        $dev.Properties.p["3076"] = [FakeProp]::new(8500); $dev.Properties.p["3077"] = [FakeProp]::new(14000)   # legal feeder
    }
    $dev.Items = [FakeList]::new(@($item))
    return $dev
}
$global:FakeDev = MakeFakeDevice
function New-Object {
    param([Parameter(Position = 0)]$TypeName, [string]$ComObject)
    if ($ComObject -eq "WIA.CommonDialog") { $d = [FakeDialog]::new(); $d.Dev = $global:FakeDev; return $d }
    if ($ComObject -eq "WIA.DeviceManager") {
        $info = [FakeInfo]::new(); $info.Dev = $global:FakeDev
        $info.Properties = [FakeProps]::new(); $info.Properties.p["Name"] = [FakeProp]::new("Fake Scanner 3000")
        return [pscustomobject]@{ DeviceInfos = @($info) }
    }
    return Microsoft.PowerShell.Utility\New-Object @PSBoundParameters
}
