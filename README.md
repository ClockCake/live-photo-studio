# 实况照片工坊

上传动态 GIF 或视频，选取 2–3 秒制作实况照片。上传静态照片时，可描述人物或物体的动作，选择阿里云百炼万相生成 1080p 视频，或选择 OpenAI 生成 GIF。成品 ZIP 包含配对的 JPG 和 MOV，模型生成的 MP4 或 GIF 也可单独下载。下载链接有效期为 30 分钟，服务器在任务完成后清除上传的文件。

## 单独生成 GIF

从首页点击「GIF 工坊」，或打开 `/gif/`。可以只写提示词，例如「一只橘猫坐在窗台上，眨一下眼睛，尾巴轻轻摆回原位」，也可以上传一张小于 50 MB 的静态 JPG、PNG 或 WebP，再描述希望它怎么动。「生成数量」可选 1–10 张，同一批共用提示词、参考图和时长。每批通过一次 OpenAI 请求生成，无论一张还是多张，都可以逐张下载原始 GIF 或一次下载 ZIP。下载链接有效期为 30 分钟。

在页面填写自己的 OpenAI API Key，费用计入该 Key 所属项目。页面在提交后清空密钥，后端仅将它用于本次 OpenAI 请求。请在本机或可信的 HTTPS 站点使用。此功能使用 `gpt-image-2.6-flare` 生成 2–3 秒动画，纯文字走图像生成接口，带参考图走图像编辑接口。个人项目需有该模型的 GIF 输出权限。[OpenAI 动图生成指南](https://developers.openai.com/api/docs/guides/image-generation#generate-animated-gif-output)

### 添加到表情库

- **Telegram**：先用 @BotFather 创建自己的机器人，再到该机器人的私聊发送 `/start`。在生成结果中展开「添加到 Telegram 贴纸包」，填写 Bot Token、你自己的 Telegram 数字用户 ID 和包名。点击创建后，工坊会把本批动图转为 VP9 视频贴纸并上传。点击返回的安装链接，在 Telegram 确认添加即可使用整包。Bot Token 仅用于本次操作。若建包时断线，在同一批结果中使用同一机器人和用户 ID 重试即可找回已创建的包。[Telegram 建包接口](https://core.telegram.org/bots/api#createnewstickerset) · [视频贴纸格式](https://core.telegram.org/stickers/webm-vp9-encoding)
- **微信**：下载 GIF（多张可用 ZIP 解压），保存到手机相册，在微信表情面板的「添加的单个表情」中点「＋」选择动图。最后一步在微信客户端内完成。

## 截取视频片段

上传视频后，拖动预览下方「截取片段」的时间轴选起点，点击「播放片段」预览画面和原声。例如将 30 秒视频的起点拖到 12 秒，保留默认 3 秒时长，生成的实况即为原片的第 12 至 15 秒。起点和时长支持按 0.1 秒微调。生成后点击「重新截取」可以继续使用同一份视频。

## 成品画质

- **上传 GIF 或视频**时，常见的方形像素素材按原分辨率导出，包括 1080p 和 4K。MOV 会重新编码为 H.264；JPG 直接取自原素材的所选帧。系统会按显示方向和像素比例处理画面，奇数边长补齐到偶数。
- **上传静态照片**时，留空「封面时间」即可保留原图作为封面。JPG 保留原有图像数据，PNG 和静态 WebP 按原分辨率转成 JPG。填写封面时间则从生成的动画选帧。AI 动画的细节、颜色和分辨率取决于模型输出，可能低于原图。结果页分别显示封面和动态的像素尺寸。
- 万相模式直接从模型输出的视频制作 MOV 和网页视频预览，保留模型输出的实际分辨率。其他模式可切换到最长边 360 像素的静音 GIF 预览。

## 运行服务

需要 Python 3.12、FFmpeg 和 ffprobe。构建容器会安装这些依赖。

```sh
docker build -t live-photo-studio .
docker run --rm -p 3000:3000 live-photo-studio
```

也可以直接运行。

```sh
python -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m uvicorn server:app --host 0.0.0.0 --port 3000 --no-access-log
```

保持单个应用进程。上传和结果文件使用实例临时存储，重启后旧下载链接失效。部署到可长期运行的容器平台时，用该平台的 HTTPS 和访问控制，并允许对应的请求体大小及转换时间。

## 启用静态照片动画

**阿里云百炼视频（默认）**使用北京地域的 `wan2.7-i2v`。在首页「选择文件」下方的「百炼 API Key」输入框粘贴华北 2（北京）地域的 Key，再选择一张静态照片，即可用自己的百炼账户生成视频。密钥通过本次表单发给本站后端，用于向百炼创建任务和查询生成结果。页面提交后会清空输入框，应用不把密钥写入浏览器存储或磁盘。请在本机或可信的 HTTPS 站点填写。[获取北京地域百炼 API Key](https://help.aliyun.com/zh/model-studio/get-api-key)

有站点共用账户时，可在服务端设置 `DASHSCOPE_API_KEY`，页面留空即使用该账户。如需使用站点的专属业务空间域名，还可设置 `DASHSCOPE_WORKSPACE_ID`。模型接受首帧和动作描述，按 1080p 生成视频。服务用上传原图作默认封面，将视频截为选定时长的静音实况。支持不超过 20 MB 的 JPG、PNG 和静态 WebP，宽高比范围为 1:8 至 8:1。[万相首帧图生视频接口](https://help.aliyun.com/zh/model-studio/image-to-video-general-api-reference)

北京地域该模型的公开价为 1080p 每秒 1 元，720p 每秒 0.60 元（2026-12-03 核对）。百炼按成功生成的视频秒数收费。本站请求 1080p 并将时长向上取整，选择 2 秒预计 2 元，选择 2.5 秒或 3 秒预计 3 元。百炼生成成功后，本地裁剪、静音、配对或重复下载不改变百炼账单。[阿里云百炼模型价格](https://help.aliyun.com/zh/model-studio/model-pricing)

**OpenAI 动图**使用服务端环境变量 `OPENAI_API_KEY`，模型为 `gpt-image-2.6-flare`，项目需具备 GIF 预览权限。此模式支持小于 50 MB 的 JPG、PNG 和静态 WebP。[OpenAI 动图生成指南](https://developers.openai.com/api/docs/guides/image-generation#generate-animated-gif-output)

设置所需服务的环境变量后重启应用。用 Docker 时，可从已配置变量的终端启动容器，例如：

```sh
docker run --rm -p 3000:3000 -e DASHSCOPE_API_KEY -e DASHSCOPE_WORKSPACE_ID -e OPENAI_API_KEY live-photo-studio
```

点击生成按钮后，服务会把照片和动作描述发送给所选服务，由配置该 Key 的账户支付费用。上传已有的动态 GIF 或视频会在服务器本地转换，短片段会循环补足时长，上传上限为 100 MB。

## 导入苹果「照片」

1. 从网页下载并解压 ZIP，保留同名的 JPG 和 MOV。
2. iPhone 可以用 [Scripting 脚本](ios/README.md#只用-iphone-导入)或随附的 [iOS 导入器](ios/README.md)，一次选择两个文件并通过系统相册接口保存。Scripting 也支持只选 MOV，在 iPhone 上重新生成实况照片。原生导入器需要 Mac 上的 Xcode。
3. 使用 Mac 时，一起将 JPG 和 MOV 导入系统「照片」，确认只生成一个带「实况」标记的项目，再用 iCloud 照片同步到 iPhone，或从「照片」通过隔空投送共享。

部分 iOS 版本在「文件」中同时选中两个文件后，可以通过分享菜单存入照片。请以「照片」中是否只出现一个可长按播放的「实况」项目确认结果。Apple 的配对保存接口见 [Capturing and saving Live Photos](https://developer.apple.com/documentation/avfoundation/capturing-and-saving-live-photos)。
