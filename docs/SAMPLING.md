# 采样绑定与试听（第一阶段）

Studio 的 note 线上形状仍是定长 7 元组；采样信息走 project sidecar 的
`sample_bindings`（按 note ID 索引），不往 note 元组里加字段。

## 数据模型

```json
{"sample_bindings": {"<note id>": {
  "source": "samples/kick.wav",
  "gain": 0.5,
  "pitch_shift_semitones": 0,
  "offset_sec": 0.0,
  "loop": false
}}}
```

- `source` 必须是 **music root 之内**的相对路径；绝对路径、`..`、越界符号链接一律拒绝。
- 只接受 `.wav`／`.mp3`／`.ogg`／`.flac`／`.m4a`；其它类型报 `unsupported sample type`。
- `gain` 0..2；`pitch_shift_semitones` -24..24；`offset_sec` 0..3600；`loop` 必须是布尔。
  `remove` 也必须是布尔（`strict boolean`）：字符串 `"false"` 不当作真值，不会删绑定。
- 绑定后源文件被删除或移出 root ⇒ `GET /api/sample` 返回 **404 `missing sample`**，不抛 500。
- `remove` 幂等：未绑定时返回 `removed: false`，且 **`no sidecar`**（不写空 project 文件）。
- 改力度/时值不改 note ID，绑定不动；改音高/起点会换 ID，绑定由保存事务里的
  `project.rekey_bindings` 迁移（先 deleted 后 id_map，无法落位进 `orphan_bindings`）。

## HTTP

- `POST /api/sample-bindings`：
  `{piece, note_id, source, gain?, pitch_shift_semitones?, offset_sec?, loop?}` ⇒ `{ok, binding}`。
  传 `{piece, note_id, remove: true}` 删除绑定。
- `GET /api/sample-bindings?piece=<id>` ⇒ `{ok, bindings}`，每项带 `url`。
- `GET /api/sample?piece=<id>&note=<note id>`：流式返回采样文件（支持 Range）。
- `GET /api/piece/<id>` 的响应也带 `sample_bindings`（含 `url`），前端直接消费。

## 人机入口

- **人**：在卷帘里选中一个或多个音符 → 工具栏「采样…」→ 填采样路径、音量、移调、循环；
  应用后绑定立即生效，音符左上角出现青点，**不需要重载曲子**。对话框里的「移除绑定」用于解绑。
- **Agent（MCP）**：`bind_sample`（piece/note_id/source/gain/pitch_shift_semitones/offset_sec/loop）、
  `list_sample_bindings`、`unbind_sample`；同样走本地服务，不需要另开窗口。
- **Agent（CLI）**：三张脸共用同一个 sidecar 与校验——
  `aimusic-studio samples list <piece>`、
  `aimusic-studio samples bind <piece> --note <id> --source samples/kick.wav [--gain 0.5 --shift 12 --offset 0.25 --loop]`、
  `aimusic-studio samples unbind <piece> --note <id>`。
  CLI 直接写 project sidecar，不需要先起本地服务；HTTP/MCP 与 CLI 读的是同一份绑定。
  sidecar 文件名用安全化后的 piece id（`edits/v1` ⇒ `<data>/projects/edits_v1.json`）。
  校验失败或未知 piece 时 CLI 只打一行错误并退出 1（`no traceback`），与 HTTP 的 400 detail 同源。
- 多个音符一起绑定时若有个别失败：已成功的会立即生效并画点，对话框保留并显示
  「已成功 N / M」；失败的音符不会被本地状态误记。
- 外部（MCP/HTTP/CLI）改绑后，已打开的页面在窗口 **regains focus** 时自动刷新 note 与轨绑定；
  也可用「重载」立即刷新（当前是本地单页，避免为绑定引入第二套轮询）。
  切换曲目时，旧请求的响应会按 piece id 丢弃，不会把旧曲绑定写到新曲上。

## 采样选择器

- `GET /api/samples` 返回 music root 下的 audio files（相对路径、排序、上限 500），由
  `samples.list_sources` 只收 `.wav/.mp3/.ogg/.flac/.m4a`，不跟随越界链接。
- 两个绑定对话框（音符「采样…」与「轨采样…」）都用 `datalist` 给出候选，仍可手输路径；
  候选只在打开对话框时拉取，不改变绑定语义。

## 导入与拖拽

- `POST /api/import-sample?name=<file>` 收原始字节 → 写到 `<root>/samples/<safe name>`；
  只收 wav/mp3/ogg/flac/m4a，重名自动加 `-1`/`-2`，沿用 32MB 请求上限；0 字节请求 400 且不落盘。
- 浏览器：支持 **drag-and-drop**——把音频拖进窗口（与 MIDI 同一条通道），或用工具栏「导入音频」；
  导入后提示相对路径，采样对话框的候选立即刷新。
- 导入只落文件，不改任何绑定；要绑到音符/轨仍走「采样…」或「轨采样…」。

## 模型不能听音频时

- `GET /api/sample-info?source=<rel>`（MCP `sample_info`）返回 `bytes`、`extension`；
  WAV 另给 `sample_rate`、`channels`、`frames`、`duration_sec`。缺文件/目录返回 404
  `missing sample`，越界或非法路径返回 400。
- 没有音频输入的模型据此判断长度/格式/节奏位置，再用文字与用户确认；
  真正的听感由人用浏览器试听，agent 不假装听过。

## 按轨采样（track sampler）

- sidecar 字段 `track_samples`：按轨序号存 `{source, root_pitch, gain, pitch_shift_semitones, offset_sec, loop}`。
  `root_pitch` 是该采样的原音高（0..127，默认 60），音符按它与自身音高的差变调。
- HTTP：`POST /api/track-samples` 传 `{piece, track, source, root_pitch?, gain?, loop?}`，
  传 `{piece, track, remove: true}` 解绑；`GET /api/track-samples?piece=<id>` 列表；
  `GET /api/sample?piece=<id>&track=<n>` 流式返回；`/api/piece` 响应带 `track_samples`。
- CLI：`samples track-list <piece>`、`samples bind-track <piece> --track 0 --source samples/kick.wav --root-pitch 48`、
  `samples unbind-track <piece> --track 0`。`/api/track-samples` 立即读到 CLI 写入；
  已缓存的 `/api/piece` 需重载（界面「重载」按钮）才反映轨绑定。
- MCP：`bind_track_sample` / `list_track_samples` / `unbind_track_sample`（工具总数 31）。
- 浏览器：试听与整曲实时播放优先用该轨的采样，`playbackRate = 2^((note - root_pitch + shift)/12)`；
  缓冲在换曲/绑定后预载，未就绪时回退三角波。

## 浏览器试听

钢琴卷帘点击/拖动音符时优先播放绑定的采样：`AudioBufferSourceNode` ＋ `decodeAudioData`，
`playbackRate = 2^(pitch_shift_semitones/12)`，再乘 `gain`、按 `offset_sec` 起播、按 `loop` 循环。
没有绑定的音符仍用原来的三角波试音。采样缓存键包含 url 与 `gain`／`pitch_shift_semitones`／
`offset_sec`／`loop`，换曲或改绑后清空；解码失败时 `falls back` 到三角波，不会静默丢音。

## 边界与未证

- 这是本地协作功能，**不是安全边界**：同账号进程可以读写本地服务；路径限制只防误用。
- 导入是最小落文件（拖拽/按钮），不做波形裁剪、淡入淡出或采样编辑器；note 绑定仍是 1:1，按轨采样是整轨单一采样，不含多 zone/力度分层。
- 浏览器实机音频链路未证（本机无头环境）；已验证的是 HTTP 契约、sidecar 落盘、迁移、
  路径/类型/数值校验与 `node --check`。
- 采样来源与许可仍由使用者负责；接第三方采样库前需回读 LICENSE 原文。

## 复跑

在解压后的源码包根目录执行：


```bash
python -m pytest src/studio/tests/test_samples.py -q -p no:cacheprovider
python -m pytest src/studio/tests -q -p no:cacheprovider
node --check src/studio/web/app.js
```
