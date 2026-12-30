---
name: re-crack-kit-win
type: atomic
capabilities: [binary-patching]
description: Windows 付费墙补丁闭环：Native PE 字节补丁、.NET IL 补丁（dnlib/dnSpy）、Electron/asar 补丁、UIA/CDP 实测、归档案例。manifest 驱动 → 字节校验 → 实测。触发词：Windows 破解、exe 补丁、PE patch、x64 字节补丁、IL patch、.NET 改判断、Electron 破解、asar 补丁、UIA 验证、付费墙绕过。Use when patching a Windows app's license or paywall check, native, .NET, or Electron.
---

# 破解套件：Windows 付费墙补丁闭环（Native PE + .NET + Electron）

定位校验入口 → 判分支 → 补丁并校验 → 用 App 自身界面实测 → 归档案例。
**三条通道**：A. Native PE 裸字节补丁（本技能原生，manifest 驱动）；C. .NET IL 补丁（dnlib + dnSpy，见「.NET 通道」）；D. Electron / asar 补丁（见「Electron 通道」）。MSIX 见「何时不用」。

## 何时使用 / 何时不用

**用**：Windows 应用的授权/会员/功能上限校验可被补丁绕过；需要补丁后启动验证；需要沉淀案例。

**不用**：
- MSIX / 商店版（`WindowsApps`）→ 包完整性保护，原地静态补丁走不通。
- 壳或混淆未脱 → 先脱壳。
- 校验算法是固定码表/生成器 → 转 [[re-keygen]]，本技能只留判定记录。

**.NET 走本技能的 C 通道**（不要按原生字节补丁做）：目录可能含 `*.runtimeconfig.json` / `*.deps.json`（.NET 5+）或只有 `.exe` + 一堆 `Netpower.*.dll` 名字的公共 SDK（.NET Framework WPF）；判据是 PE 头 CLR Runtime Header 非零 / 导入 `mscoree.dll` / `_CorExeMain`。详见下方「.NET 通道」。

**兄弟技能缺失时**：[[re-ghidra]] / [[re-ida]] 是反编译器，缺失可用 `dumpbin /disasm`、`objdump -d`、`strings` 手工替代；[[re-keygen]] / [[re-anti-analysis]] / [[re-license]] 是判定边界，缺失时停在判定/定位阶段。

## 目标识别（1 分钟）

右键目标图标 → 打开文件所在的位置，看目录与任务管理器：

| 线索 | 类别 | 路由 |
| :--- | :--- | :--- |
| 路径含 `WindowsApps` / `APP_1s` | MSIX / 商店版 | 高限制，先做可行性评估 |
| 含 `resources\app.asar`、`chrome_elf.dll` | Electron / CEF | 本技能 D 通道：改 asar 内 renderer 明文 JS（`references/electron-asar.md`） |
| 含 `WebView2Loader.dll` | WebView2 混合 | 先分清壳层与页面层 |
| 含 `*.runtimeconfig.json`、`*.deps.json` | .NET 5+ | 走 C 通道（`references/dotnet-paywall.md`） |
| 含 `Qt5Core.dll` / `flutter_windows.dll` | Qt / Flutter | UIA 树可能不可见，先 `dump` |
| 仅主 `.exe` + 常规 `.dll` | **Native PE** | 本技能 A 通道 |
| 主 `.exe` + `Netpower.*.dll` / `*.deps.json` / 同样大小写杂的 SDK DLL | **.NET 公共 SDK** | 本技能 C 通道 |
| 任务管理器进程名带 `(32 位)` | x86 / 否则 x64 | 决定 PE32 / PE32+ |
| 主 exe 只有几十万字节，同级 `Modules\` / `skin\` 为空 | **Launcher 空壳** | 别改它；到 `%ProgramData%\<厂商>\<产品>\modules\` 找按需模块 |

**Launcher 陷阱（必查）**：用户/快捷方式给的 exe 可能只是启动器。判据：文件 < 1 MB、`Modules\` 空、`FileVersion` 与 `ProductVersion` 不同、目录里只有 `skin\font\`。按它改永远无效——业务与付费逻辑在 `%ProgramData%\<厂商>\<产品>\modules\<Module>\<ver>\` 的按需模块里，经常 5+ 个历史版本并存，取最新时间戳目录。

## 0. 工具链自检与补齐（新机器先做这一步）

技能只带脚本，不带第三方工具。换机器后先跑自检，缺什么补什么：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\install-toolchain.ps1            # 检查 + 补齐必需工具
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\install-toolchain.ps1 -VerifyOnly  # 只检查
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\install-toolchain.ps1 -WithGhidra  # 另装 Ghidra(约 550MB)
```

脚本会检测并安装：Python ≥3.9（优先用 DSH 自带运行时）、Sysinternals `strings`、`radare2`、OpenJDK 21、`jadx`、`apktool`、`x64dbg`、可选 `ghidra`；并自动写入用户 `PATH` 与 `JAVA_HOME`。已有的工具不会重装，**幂等**。网络受限时可加 `-Proxy http://127.0.0.1:7890`。

> `dumpbin`/`objdump` 无需单独装：`rabin2 -I -S -i -z` 与 `radare2` 覆盖同等能力；Ghidra 非必需。

## 工具准备

```powershell
$PY = "$env:LOCALAPPDATA\Programs\DeepSeek Harness\resources\app\runtime\primary-runtime\dependencies\python\python.exe"   # DSH 自带 3.12；无 DSH 时用 python 3.9+
& $PY scripts\patcher_win.py selftest   # 应输出 selftest ok
where.exe strings radare2 rabin2 jadx apktool java 2>$null
```

`verify-ui-win.py` 走 PowerShell + .NET `System.Windows.Automation`，无外部依赖。
**权限**：终端需与目标进程同权——目标以管理员运行时，终端也要管理员，否则 UIPI 会拦住 UI 操作。

## 操作步骤

### 1. 定位校验入口

```powershell
$EXE = "C:\path\to\SomeApp.exe"
strings -a $EXE | Select-String -Pattern "vip|member|premium|trial|expired|license|upgrade"
# 有 PDB 或符号时看函数名；没有就用反编译器找字符串交叉引用
dumpbin /disasm $EXE > disasm.txt
```

字符串 → 交叉引用 → 候选函数。产出：候选函数 VA、它属于哪个判断。

### 2. 判分支

- 校验是可改的判断分支或上限比较 → **A 字节补丁**（本技能）。
- 校验是 .NET 托管程序集里的布尔属性/比较 → **C IL 补丁**（本技能，见下节）。
- 校验依赖固定码表或生成器 → **B 码重建**，转交 [[re-keygen]]，本技能只留判定记录。
- 两者都有 → 先 B 出码，再 A 改分支做保险。

x86/x64 指令变长（1–15 字节），**不支持**自动分支编码：只能显式给 `raw` 替换字节，`orig_hex` 由 build 读回比对。

### 2C. .NET IL 补丁通道（dnlib + dnSpy）

完整 playbook 见 `references/dotnet-paywall.md`。最小闭环：

```powershell
# 判据：PE 头 CLR Runtime Header 非零 / 导入 mscoree.dll / _CorExeMain / 有 *.deps.json
$d = 'C:\ProgramData\<厂商>\<产品>\modules\<Module>\<ver>'
& dnSpy.Console.exe --no-color -t "<命名空间.类型>" "$d\<关键>.dll"     # 单类型反编译最稳
& ildump.exe "$d\Main.exe" find "get_IsVip"                              # 全类型扫 IL 操作数，别按业务方法名找
```

补丁（dnlib，清空指令后重填，不重编译、不重签）：

```csharp
var mod = ModuleDefMD.Load(dllPath, new ModuleCreationOptions());
var m = mod.Find("Ns.Type", false).FindMethod("get_IsVip");
m.Body.Instructions.Clear();
m.Body.Instructions.Add(OpCodes.Ldc_I4_1.ToInstruction());
m.Body.Instructions.Add(OpCodes.Ret.ToInstruction());
m.Body.ExceptionHandlers.Clear();
m.Body.Variables.Clear();
m.Body.MaxStack = 1;
m.Body.UpdateInstructionOffsets();
mod.Write(outPath);
```

- **找门禁**：判断常被编译器搬进异步状态机 `Type/<Method>d__N::MoveNext`，按业务方法名搜不到；要全类型扫 `callvirt …get_IsVip` 的调用点。
- **改点优先级**：改共享 SDK 的单个 getter > 改业务 exe 的十处调用点；同时短路的第二 getter（`IsPermanentVip` 之类）做保险。
- **不用重签**：`PublicKeyToken=null` 无强名；Authenticode 只影响属性页，.NET 加载器不校验。
- **零侵入验证**：整目录复制 → 只替换目标 DLL → 从副本 exe 启动；不写 `%ProgramData%`（ACL 常只给管理员）。

### 2D. Electron / asar 通道（改 renderer 明文 JS）

完整 playbook 见 `references/electron-asar.md`。最小闭环（4 步）：

1. **判 fuse 能不能原地改**：exe 里找哨兵 `dL7pKGdnNz796PbbjQWNKmHXBZaB9tsX`，后 1 字节 version、1 字节数量、N 字节状态；V1 第 4 位（0 起）`EnableEmbeddedAsarIntegrityValidation` 为 `0` 才可原地改，`1` 会拒载。
2. **找定义点**：`renderer/` 全目录 grep `checkFeatureUnlocked`，取「定义形态」那个共享 store（不是各处调用点）。
3. **等长替换**：`scripts\asar_patch.py apply --asar <app.asar> --spec edits.json`，`find` 唯一匹配、`replace` 不长于 `find`、空格 pad 回原长；之后 `node --check` 抽出的 entry。
4. **实测**：`scripts\cdp_eval.mjs eval <url子串> <expr>` 读回 store（UIA 在 Electron 上通常为空）。

### 3. 生成 manifest

```powershell
python scripts\patcher_win.py build --app "$EXE" --spec sites.json --out manifest.json
```

`sites.json`（`target.binary_relpath` 仅在 `--app` 传目录时使用；`--app` 传 `.exe` 本身时可省略）：

```json
{
  "target": {"binary_relpath": "SomeApp.exe", "arch": "x86_64"},
  "sites": [
    {"id": "vip-predicate", "va": "0x14000CE110", "kind": "raw", "replacement_hex": "b801000000c3"}
  ]
}
```

`kind` 只接受 `raw`。其他 kind 会直接 `SystemExit`——Windows 通道不实现 ARM64 分支编码。
`va` 是运行时虚拟地址（含 ImageBase）。build 用 `RVA = VA - ImageBase` 匹配节表，再算 `文件偏移 = RVA - VirtualAddress + PointerToRawData`；落在零填充区会报错。
manifest 固定 `schema: 2` + `target.platform: "windows"`，macOS 侧的 `schema != 1` 校验会直接拒绝它，不会误读。

### 4. 写入

```powershell
python scripts\patcher_win.py apply --app "$EXE" --manifest manifest.json
```

前置：目标二进制 sha256 等于 manifest 的 `binary_sha256`（或全部站点已是替换字节）。
逐点比对 `orig_hex` 才写。备份是 `binp + ".orig"`，只在不存在时创建。
**运行中的 exe 被内核独占锁定**：先关主进程和托盘/后台进程，否则 `apply` 报文件被占用。
写入 `C:\Program Files\` 需要管理员终端。
可选开关：`--strip-signature` 清掉 Authenticode 安全目录；`--update-checksum` 重算 PE CheckSum。两者默认关，加载器对用户态 EXE 不校验 CheckSum。

### 5. 校验

```powershell
python scripts\patcher_win.py verify --app "$EXE" --manifest manifest.json
python scripts\patcher_win.py revert --app "$EXE" --manifest manifest.json   # 回滚
```

verify 输出每个站点 `PATCHED` / `ORIGINAL` / `UNKNOWN`，全部 `PATCHED` 才返回 0。

### 6. UIA 实测

```powershell
python scripts\verify-ui-win.py dump  "SomeApp.exe"
python scripts\verify-ui-win.py probe "SomeApp.exe" "Member Center"      # 只查不点
python scripts\verify-ui-win.py click "SomeApp.exe" "Member Center"
python scripts\verify-ui-win.py wait  "SomeApp.exe" "VIP" 5              # 只等不点
```

`<window>` 是 1-based 索引，或窗口标题子串。`probe`/`wait` 不点击，`click` 才调用 `InvokePattern`。
Electron / Flutter / Direct2D 自绘窗口的 UIA 树可能为空，`dump` 看不到节点时改用坐标点击；Electron 优先用 CDP（`scripts\cdp_eval.mjs`，见「Electron 通道」）。

### 7. 归档案例

案例**不放在技能目录内**（会随安装器整目录复制走）。写到 `%USERPROFILE%\.dsh\redteam\engagements\re-crack-kit-win\`，无 `index.md` 时先建表头，再在其中的 `index.md` 加一行，按 `references/case-template.md` 的模板写案例文件。首行必须是版本限定。

```powershell
$DIR = "$env:USERPROFILE\.dsh\redteam\engagements\re-crack-kit-win"
New-Item -ItemType Directory -Force -Path $DIR | Out-Null
if (-not (Test-Path "$DIR\index.md")) {
  "# 案例索引（LOCAL-ONLY）`n`n| 案例 | 应用 | 版本 | 架构 | 分支 | 状态 |`n|---|---|---|---|---|---|" | Set-Content "$DIR\index.md"
}
```

## 参考

- `references/electron-asar.md` — Electron / asar 通道完整 playbook（asar 公式、fuse 判读、定义点 vs 调用点、多门禁联动表、CDP 实测、失败模式）
- `references/dotnet-paywall.md` — .NET IL 补丁完整 playbook（Launcher 陷阱、SDK 集中判定、异步状态机、dnlib 补丁模板、失败模式）
- `references/case-template.md` — 案例归档模板

## 失败模式

- 改错偏移：只改对第一个字节 → 检查 `PointerToRawData` 与 `SizeOfRawData`，VA 要减 `ImageBase`。
- `apply` 报文件被占用 → 关掉主进程和托盘进程；管理员终端才能写 `Program Files`。
- UIA 点不中 → 终端权限低于目标进程（UIPI）；自绘窗口没有 UIA 节点；`<window>` 索引漂移。
- 实测通过但重启失效 → 校验在共享标志或运行时不变量里，单点补丁不够。
- 补丁后程序崩 → x86 指令变长，替换字节长度与 `orig_hex` 不等长会截断相邻指令；改回 `revert` 重来。
- Electron 改完不退/无反应 → 启动环境里带 `ELECTRON_RUN_AS_NODE=1`（exe 被当 Node 跑，exit 9 无输出）；先 `Remove-Item Env:ELECTRON_RUN_AS_NODE`。
- Electron 改完启动报 asar 校验失败 → 先判 fuse idx4（`EnableEmbeddedAsarIntegrityValidation`）；为 1 时原地改会被拒载。
- Electron 启动日志指数增长（实测到 GB 级）→ stdout/stderr 重定向到管道后又杀了父进程，EPIPE 死循环；先杀进程再删的日志。
- 旧 state 干扰：先用干净的 state 目录再跑。
