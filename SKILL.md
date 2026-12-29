---
name: re-crack-kit-win
type: atomic
capabilities: [binary-patching]
description: Windows Native PE 付费墙补丁闭环（PE32/PE32+、x86/x64、UIA 实测）。manifest 驱动补丁 → 字节校验 → UIA 实测 → 归档案例。触发词：Windows 破解、exe 补丁、PE patch、x64 字节补丁、UIA 验证、付费墙绕过。Use when patching a native Windows PE app's license or paywall check.
---

# 破解套件：Windows Native PE 补丁闭环

定位校验入口 → 判分支 → 生成 manifest → 补丁并校验 → 用 App 自身界面实测 → 归档案例。
只覆盖 **Native PE**（C/C++/Rust/Delphi 等）。.NET / Electron / MSIX 走别处，见「何时不用」。

## 何时使用 / 何时不用

**用**：Windows 原生 PE 的授权/会员/功能上限校验可被字节补丁绕过；需要补丁后启动验证；需要沉淀案例。

**不用**：
- .NET（WPF/WinForms，目录含 `*.runtimeconfig.json` / `*.deps.json`）→ 改 IL 元数据，不是裸字节。
- Electron / CEF（`resources\app.asar`、`chrome_elf.dll`）→ 改前端资产。
- MSIX / 商店版（`WindowsApps`）→ 包完整性保护，原地静态补丁走不通。
- 壳或混淆未脱 → 先脱壳。
- 校验算法是固定码表/生成器 → 转 [[re-keygen]]，本技能只留判定记录。

**兄弟技能缺失时**：[[re-ghidra]] / [[re-ida]] 是反编译器，缺失可用 `dumpbin /disasm`、`objdump -d`、`strings` 手工替代；[[re-keygen]] / [[re-anti-analysis]] / [[re-license]] 是判定边界，缺失时停在判定/定位阶段。

## 目标识别（1 分钟）

右键目标图标 → 打开文件所在的位置，看目录与任务管理器：

| 线索 | 类别 | 路由 |
| :--- | :--- | :--- |
| 路径含 `WindowsApps` / `APP_1s` | MSIX / 商店版 | 高限制，先做可行性评估 |
| 含 `resources\app.asar`、`chrome_elf.dll` | Electron / CEF | 不走 PE 通道 |
| 含 `WebView2Loader.dll` | WebView2 混合 | 先分清壳层与页面层 |
| 含 `*.runtimeconfig.json`、`*.deps.json` | .NET | 不走 PE 通道 |
| 含 `Qt5Core.dll` / `flutter_windows.dll` | Qt / Flutter | UIA 树可能不可见，先 `dump` |
| 仅主 `.exe` + 常规 `.dll` | **Native PE** | 本技能 |
| 任务管理器进程名带 `(32 位)` | x86 / 否则 x64 | 决定 PE32 / PE32+ |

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
- 校验依赖固定码表或生成器 → **B 码重建**，转交 [[re-keygen]]，本技能只留判定记录。
- 两者都有 → 先 B 出码，再 A 改分支做保险。

x86/x64 指令变长（1–15 字节），**不支持**自动分支编码：只能显式给 `raw` 替换字节，`orig_hex` 由 build 读回比对。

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
Electron / Flutter / Direct2D 自绘窗口的 UIA 树可能为空，`dump` 看不到节点时改用坐标点击。

### 7. 归档案例

案例**不放在技能目录内**（会随安装器整目录复制走）。写到 `%USERPROFILE%\.dsh\redteam\engagements\re-crack-kit-win\`，无 `index.md` 时先建表头，再在其中的 `index.md` 加一行，按 `references/case-template.md` 的模板写案例文件。首行必须是版本限定。

```powershell
$DIR = "$env:USERPROFILE\.dsh\redteam\engagements\re-crack-kit-win"
New-Item -ItemType Directory -Force -Path $DIR | Out-Null
if (-not (Test-Path "$DIR\index.md")) {
  "# 案例索引（LOCAL-ONLY）`n`n| 案例 | 应用 | 版本 | 架构 | 分支 | 状态 |`n|---|---|---|---|---|---|" | Set-Content "$DIR\index.md"
}
```

## 失败模式

- 改错偏移：只改对第一个字节 → 检查 `PointerToRawData` 与 `SizeOfRawData`，VA 要减 `ImageBase`。
- `apply` 报文件被占用 → 关掉主进程和托盘进程；管理员终端才能写 `Program Files`。
- UIA 点不中 → 终端权限低于目标进程（UIPI）；自绘窗口没有 UIA 节点；`<window>` 索引漂移。
- 实测通过但重启失效 → 校验在共享标志或运行时不变量里，单点补丁不够。
- 补丁后程序崩 → x86 指令变长，替换字节长度与 `orig_hex` 不等长会截断相邻指令；改回 `revert` 重来。
- 旧 state 干扰：先用干净的 state 目录再跑。
