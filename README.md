# InterviewMaster

Windows 面试练习和会议复盘工具。应用用 WASAPI 采集系统播放声或麦克风，用 sherpa-onnx 在本机流式转写，再通过 Codex App Server 生成回答和会议纪要。

## 启动

1. 准备 Windows 10/11、uv 和已登录 ChatGPT 的 Codex Desktop 或 Codex CLI。使用 CLI 时可通过 `codex login` 登录。开发验证使用 Python 3.13 和 Codex CLI 0.169.1。 [安装 uv](https://docs.astral.sh/uv/getting-started/installation/)
2. 双击 `setup.bat`。它会安装锁定的依赖，并下载和校验 X-ASR 中英流式转写模型（约 128 MiB）。升级前已安装的 Zipformer 可在 X-ASR 文件缺失时继续使用。 [X-ASR 模型文档](https://k2-fsa.github.io/sherpa/onnx/x-asr/index.html)
3. 双击 `start.bat` 打开主窗口，或双击 `start-floating.bat` 仅显示悬浮球。主窗口顶部显示 Codex 登录状态。可以先输入一道面试题试用，再根据需要开启采音。

## 使用

主界面并排显示实时转写、回答建议和会议总结。回答要求、会议背景和资料选择在上方，可在采音期间随时编辑。

- **悬浮球**　默认置顶在屏幕右上方。单击打开或切回 InterviewMaster，按住可拖动。主窗口里的「收起到悬浮球」隐藏窗口，保留当前会话。球上亮起红点表示正在采音，右键菜单可退出应用。
- **实时转写**　选择系统音频或麦克风，再点击「开始采音」。首次加载转写模型时会先缓冲开头的声音，停止时会完成最后一句转写。状态行会显示当前转写模型，X-ASR 支持中英混读并输出标点。系统音频包含选定设备上正在播放的所有声音。切换耳机后可以刷新设备列表。窗口获得焦点时，`F8` 开始或停止采音。
- **复制转写**　点击左侧「复制」即可复制到剪贴板。有选区时复制所选文字，否则复制整个转写区。选中文字后也可按 `Ctrl+C`。
- **回答建议**　按 `Enter` 提交输入的题目，或按 `F9` 从可见转写找最近的实质面试题。自动提问判断最新一句，可跳过闲聊、设备确认和会议安排。正文逐段显示，完成后可查看首字和总用时。用「取消」或 `Esc` 终止回答。
- **回答要求**　在主界面填写面试方向、个人背景、表达偏好和回答格式，点击「保存」后可跨重启使用。默认延续最近 3 轮完成的问答，修改并保存设置会重置问答上下文。
- **会议总结**　可填写会议背景并选择 TXT、Markdown、DOCX 或带文字层的 PDF。采音期间默认每分钟检查一次，有新定稿转写时更新纪要。可以关闭「每分钟」，或点击「立即总结」手动更新。勾选「用于提问」后，回答会引用最新完成的纪要和会议背景。
- **清屏**　清空转写区、输入框、回答和会议总结，取消正在生成的内容，并重置问答上下文。已保存的回答要求仍会用于下一次提问。采音开启时会重开转写流，接着显示新内容。
- **模型和速度**　顶部从 Codex 读取模型目录，优先选用 `gpt-6.2-sol`，也可下拉选择或输入模型 ID。速度默认跟随 Codex，可切换标准、Fast 或模型目录提供的 Ultrafast。设置应用于下一次回答，加速档可能消耗更多 Codex 额度。 [Codex 速度档位](https://developers.openai.com/codex/speed/)
- **本地资料**　把简历或项目资料放入 `资料` 文件夹，点击「重建索引」。支持 TXT、Markdown、DOCX 和带文字层的 PDF。相关片段会显示在回答下方。
- **复盘**　点击「导出复盘」将转写、回答、来源和当前会议总结另存为 Markdown。

音频和索引在本机处理。生成会议总结时，发送当前转写区的文字、会议背景和所选资料的文字给 Codex。自动更新使用已定稿的转写，同一时间只生成一份纪要。问答可以与纪要更新同时进行，并使用手动问题、当前可见的转写、回答要求，以及开启时的最近问答和会议上下文。回答设置保存在本机的 `%LOCALAPPDATA%\InterviewMaster\answer-settings.json`。复盘由用户主动导出，包含本次会话中已完成的记录。

## Codex App Server

应用通过本机子进程的 stdio JSON-RPC 连接 `codex app-server`。空闲时按所选模型和速度提前准备一条空白临时线程，提交时才发送本轮输入。每条线程只用于一次回答。应用采用当前 Codex 的 ChatGPT 登录态和用量额度。`INTERVIEWMASTER_CODEX` 可指定 Codex 可执行文件，`INTERVIEWMASTER_MODEL` 可预填启动时的模型选择。 [Codex App Server 文档](https://developers.openai.com/codex/app-server/)

采音及转写方案参考了 Northough 的 Windows 会议助手，界面、资料检索和回答客户端为本项目实现。 [参考项目](https://github.com/Northough/meeting-copilot)

## 许可证

项目源码采用 [MIT 许可证](LICENSE)。语音模型由安装脚本单独下载，模型权重和第三方依赖各自适用上游许可。 [X-ASR 模型许可](https://huggingface.co/GilgameshWind/X-ASR-zh-en)
