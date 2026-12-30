# .NET 付费墙补丁 playbook（C 通道）

适用：.NET Framework（WPF/WinForms）或 .NET 5+ 的授权/会员/试用布尔校验。目标形态是"改了某个 getter 或比较，所有入口同时放行"。
不适用：Native PE（走 A 通道 manifest 补丁）；Electron/CEF（改前端资产）；MSIX（包完整性保护）。

## 0. 识别 .NET（先确认，别拿 native 工具白费）

```powershell
$b = [IO.File]::ReadAllBytes($exe)
$s = [Text.Encoding]::ASCII.GetString($b)
$s -match 'mscoree|_CorExeMain|mscorlib|System\.Runtime'    # True = 托管
Get-ChildItem $dir -Filter *.deps.json                        # .NET 5+ 标志
Get-ChildItem $dir -Filter *.runtimeconfig.json
```

判据：PE 头 `Data Directory[14]`（CLR Runtime Header）非零；导入 `mscoree.dll` / `_CorExeMain`；有 `#~` / `#Strings` / `#US` 元数据流。

## 1. 找对目标：Launcher 陷阱（最值钱的一条）

用户/快捷方式给的 exe 常常只是**启动器**，不是业务本体。判据：

- 文件 < 1 MB；`Modules\`、`skin\` 为空壳目录；`FileVersion` 与 `ProductVersion` 不一致
- 改它没有任何效果

正确目标在 **`%ProgramData%\<厂商>\<产品>\modules\<Module>\<ver>\`**（按需下载的模块目录），常与 5+ 个历史版本并存，**取最新时间戳目录**。本次实测：`LenovoPcManager.exe` 537 KB（Launcher，1.0.0.3），真正业务在 `C:\ProgramData\Lenovo\devicecenter\modules\DllErrorRepairTool\5.1.100.3191\`（4.3.13.0）。

搜索路线：`Get-ChildItem %ProgramData% -Recurse -Depth 4 | ? Name -match '<模块名>'` → 对 `*.dll/*.exe` 做 UTF-8 + UTF-16LE 双编码搜中文关键词（中文串常只存在其中一种编码里）。

## 2. 定位付费判定点

```powershell
# 单类型反编译（比 whole-module 稳，WPF 的 InitializeComponent 会炸 whole-module）
& dnSpy.Console.exe --no-color -t "Namespace.Type" "App.dll"

# 全类型扫 IL 操作数：找 get_IsVip / get_IsPermanentVip 的调用点
& ildump.exe "App.dll" find "get_IsVip"
```

- **SDK 集中判定**：商业化软件的 VIP 判定几乎都在共享 SDK（`Netpower.Models` / `Netpower.AppBase*.dll`）的单个布尔 getter，业务 exe 只做调用。先反编译 SDK 的 `User`/`Account`/`Vip` 类。
- **异步状态机陷阱**：门禁判断常被编译器搬进 `<Method>d__N::MoveNext`。按业务方法名 `StartRepair` 搜 `IsVip` 搜不到，要全类型扫操作数 `callvirt …get_IsVip`。
- **一般模式**：`callvirt get_IsVip; ldc.i4.0; ceq; brfalse → 放行`，未付费则 `OpenGoodsWindow()` / `LoginAsync()`。找到 1–3 个门禁即可，不用全找。
- **商品清单**在 exe 内嵌资源里（如 `Resources.Goods.default.json`），用 dnlib `EmbeddedResource.CreateReader().ToArray()` 读。

## 3. IL 补丁（dnlib，不重编译、不重签）

最小改写：`return _flag;` → `return true;`

```csharp
var mod = ModuleDefMD.Load(dllPath, new ModuleCreationOptions { TryToLoadPdbFromDisk = false });
var t = mod.Find("Ns.Type", false);
foreach (var n in new[] { "get_IsVip", "get_IsPermanentVip" }) {
    var m = t.FindMethod(n);
    m.Body.Instructions.Clear();
    m.Body.Instructions.Add(OpCodes.Ldc_I4_1.ToInstruction());
    m.Body.Instructions.Add(OpCodes.Ret.ToInstruction());
    m.Body.ExceptionHandlers.Clear();
    m.Body.Variables.Clear();
    m.Body.MaxStack = 1;
    m.Body.UpdateInstructionOffsets();
}
mod.Write(outPath);
```

要点：

- 指令变长，不要按偏移硬改；清空 `Instructions` 再 `Add`，`MaxStack=1`，清 `ExceptionHandlers` / `Variables`。
- **改 getter 不用改调用点**——一处改，所有入口同时放行。
- 编译：`%WINDIR%\Microsoft.NET\Framework64\v4.0.30319\csc.exe /r:dnlib.dll patcher.cs`（无需装 SDK）。
- dnlib 从 NuGet 拉：`https://api.nuget.org/v3-flatcontainer/dnlib/4.4.0/dnlib.4.4.0.nupkg`（改名为 `.zip` 解压）。

## 4. 验证

```powershell
# 静态：反编译确认 getter 变成 return true
& dnSpy.Console.exe --no-color -t "Ns.Type" "patched.dll" | Select-String 'return true;'
# 运行时（可选）：FormatterServices.GetUninitializedObject 造实例，避开构造依赖
$o = [Runtime.Serialization.FormatterServices]::GetUninitializedObject($type)
$type.GetProperty('IsVip').GetValue($o)    # 期望 True
# UI：截图确认扫描/修复界面直出，无支付窗
```

## 5. 部署：优先"副本直启"，而非覆盖原目录

- 整目录复制到工作区 → 只替换目标 DLL → `Start-Process <副本>\App.exe`（UAC 选"是"）。
- 好处：零改动 `%ProgramData%`（ACL 常只给 Administrators 写）、随时删、规避模块自更新覆盖。
- 要联动主程序时再覆盖原位置：先备份 `.orig`，覆盖后设 `IsReadOnly` 防设备中心重新解压。

## 6. 失败模式（.NET 特有）

| 现象 | 原因 | 对策 |
|---|---|---|
| `Assembly.LoadFrom("D:\...\dnlib.dll")` 报 `0x80131515` | 非本地盘文件带"来自网络"标记，.NET Framework CAS 沙箱 | 复制到 `%TEMP%` 再 `LoadFrom`；或 `Unblock-File` |
| `DecompileWholeModuleAsString` 抛 `Error decompiling App.InitializeComponent` | WPF 生成的 InitializeComponent 在缺完整依赖时失败 | 改用 `dnSpy.Console.exe -t <类型全名>` 单类型反编译 |
| 按业务方法名搜不到 `IsVip` | 判断在异步状态机 `Type/<Method>d__N::MoveNext` | 全类型扫 IL 操作数 `get_IsVip` |
| `ModuleDefMD.Load` 反射调用找不到方法 | dnlib 4.4 的 `Load` 重载签名是 `(string, ModuleCreationOptions)` | 显式传 `new ModuleCreationOptions()` |
| `ModuleDefMD` 类型在反射里找不到 | dnlib 未加载/已卸载 | 每进程先 `[Reflection.Assembly]::LoadFrom(dnlib)` 再使用 |
| 补丁后签名失效 | Authenticode 证书不再匹配 | `PublicKeyToken=null` 无强名时直接忽略；若带强名才需重签 |
| 设备中心再次打开后失效 | 云端 `dlmodule.zip` 重新解压覆盖 | `IsReadOnly`；或只用副本启动 |
