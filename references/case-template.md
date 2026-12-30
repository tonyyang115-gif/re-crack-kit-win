# 案例模板

每个案例文件**首行**必须是版本限定，留空视为未完成：

```markdown
> 版本限定：仅对 <app> <version> <arch> 成立，换版本需重跑定位。

## 目标指纹
- app / version / exe 路径 / PE32 或 PE32+ / 架构 / binary sha256
- Electron：fuse wire（如 `01 08 10110001`）与 idx4（完整性校验）

## 分支与定位链
- 分支：A / B / C / D
- 定位链：字符串 → 交叉引用 → 校验入口

## 常量与补丁点
- VA、orig_hex、replacement_hex（全部集中在 `## 常量` 一节）
- Electron：entry 路径 / 绝对偏移 / size / find→replace 等长对

## 实测结果
- 操作路径 / 预期 / 实际（含 UIA 截图或 `dump` 输出；Electron 用 CDP 的 store 回读 + 截图）

## 踩坑
- 现象 / 原因 / 对策
```
