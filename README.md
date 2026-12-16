# 映格 · 桌面分镜工作台

适用于 Windows 的本地短视频工作台。JavaScript 提供分镜编辑与预览，Python 管理 SQLite 项目、生成任务、媒体文件和 FFmpeg 导出。

## 第一次打开

1. 双击项目目录的「映格分镜工作台.exe」，也可以双击 Start.cmd 运行源代码版。新电脑从源码安装时，先安装 Python 3.10+、Node.js 22+，再双击 setup.cmd。
2. 在「套餐设置」查看模型和接口。填写一次百炼 Token Plan 专属 Key 后点击「保存配置」。已配置的电脑可以直接开始创作。Windows 使用当前用户的 DPAPI 加密密钥。
3. 打开自带的「雨巷咖啡馆」项目，点击播放预览。点击「导出视频 → 分镜预演」可将四张参考图和字幕导出为 20 秒 MP4。

## 用套餐生成

### 镜头详情里的「高级」

选择场景和人物资产后，在「高级」点击场景缩略图或「标记人物站位」。选中人物，在场景原图上点一下人物脚下的位置，拖动可微调，然后点「保存站位」。可逐个标记多人，应用于当前分镜或本片段。需要指定朝向、走位终点或地标时，展开「朝向与走位」。如果只给本镜上传了一张场景参考图，也可以直接在这张图上标记，站位随该分镜保存。

保存后，直接点「生成当前分镜」或「生成片段」，可在确认窗口展开「查看本次人物站位」。工作台会按各镜的出场人物制作带编号的站位图，随场景原图和人物资产发给万相。创作助手在同一次对话中把旧稿里的位置调整为本次标记，沿用剧情和台词。先前生成的版本可以继续在「版本」中查看。

在「高级 → 本场景多机位九宫格」点击「设置九宫格」。可从本地上传或从资产库选择一张已排好的 3×3 拼图，也可选九张独立机位照片，按从左到右、从上到下的顺序排列。依次点击两个格子可交换位置。选择「AI 生成」会让千问参照当前场景原图绘制九个角度，可以补充门窗位置、家具布局等要求。在任务里预览九宫格，点击「确认使用九宫格」后生效。

同一场景资产的九宫格会随它用于其他分镜和项目。生成当前分镜或整段时，万相会收到场景参考和站位要求，可按运镜选择角度。点击某一格可指定本镜主机位，工作台会额外传入该格的单独图片。整段仍按分镜时间码一次生成。九宫格可按需设置，随时可以直接生成视频。

### 用自己的素材快速出片

打开左侧「快速出片」，上传人物、场景或道具的图片，或从资产库勾选图片。可以只用其中一类。AI 会为每项素材安排出场，按所选视频模型的参考图数量和片长分配片段。填写创意、时长和画幅，然后点「一键生成完整视频」。默认生成 15 秒竖屏短片。创意留空时，DeepSeek 会依据选入的素材编写故事。

DeepSeek 把剧本拆成片段，为每段规划分镜数量、时长、动作、运镜和台词。Wan 3.0 单次支持 2–30 秒，HappyWan 支持 2–45 秒。默认 15 秒用一个片段，段内几个分镜共用一次万相生成。60 秒通常分为两个片段，切点可按剧情调整。工作台把已完成片段的实际画面和提示词交给下一段，在本机合成 MP4 和 SRT。中断后在「任务与导出」点「继续原任务」，可复用原提交和已下载的片段。[万相 3.0 视频生成指南](https://help.aliyun.com/zh/model-studio/wan3-video-generation-guide)

点击「开始对话」后，在映格内查看回复、补充要求和确认工具操作。需要确认视频命令时，对话中会显示本次任务的命令和可选操作。可切换到其他镜头，在「任务与导出 → 打开对话」返回原会话。单镜头视频会出现在分镜卡的「版本」里，也可从已完成的任务直接保存 MP4。

对话页上方及操作确认区提供「自动审批工具」开关，也可在「套餐设置 → 创作会话审批」保存偏好。默认逐项确认。开启后应用到全部创作会话，包括当前等待确认的操作，重启后保留。工作台会自动允许写文件、执行命令及提交生成，生成操作可能消耗套餐额度。创作问答继续由用户作答。自动确认会写入对话记录，关闭开关后恢复逐项确认。

「任务与导出」默认显示全部项目的历史，每条记录标有来源项目。切换「当前项目」可查看本项目任务及生成这版分镜的草案。删除项目时，任务和现有对话默认转为只读存档，可在「全部项目」查看。勾选「同时删除所选项目的任务历史」或单独删除一条任务，会将相应记录从历史列表移除。

Windows 版使用系统信任的证书验证百炼连接。升级前已在旧终端运行的任务，可以在该会话结束后从映格内继续。[Node.js 系统证书说明](https://nodejs.org/learn/http/enterprise-network-configuration)

- 在「剧本与简报」填写片名、主题、风格、画幅和目标时长，点击「生成剧本与分镜」开始与 DeepSeek 创作。这份简报随草案保存。在「任务与导出」预览并采用草案时，新片名会建立独立项目。如果沿用原片名，空项目会接收分镜，已有剧本或镜头的项目会另存为「原片名 · 新分镜」。每张分镜卡都可以编辑画面、台词、参考图和万相提示词。
- 若要修改当前项目的简报，点击「保存简报」。更改片名后，可以明确选择「重命名当前项目」，也可以选择「新建独立项目」从空分镜开始。
- 在「创作简报 → 人物、场景与道具资产图」可勾选或批量导入图片，也可以按人物、场景或道具筛选后点「全选当前结果」。简报支持超过 10 张资产图，工作台会把较多的图片编成带编号的图表，连同完整素材清单发给 DeepSeek。每项所选素材都要写入剧本，并在至少一个对应分镜中引用。Wan 3.0 每段最多直接引用 10 张图，HappyWan 最多 50 张。多人戏可跨镜安排。预览草案时展开「素材出场」可查到每项资产所在的镜头，采用后也可以在镜头详情调整。
- 在「镜头详情 → 镜头与提示词」一起编辑画面、运镜、台词和万相提示词。「本镜参考图」按编号列出本地上传的图片及所选人物、场景和道具。点击「AI 编写与优化」，可选择当前分镜或整个片段，再选择要编写的内容。单镜支持勾选参考视频版本。整段会结合各镜当前选用的版本、参考图和前后切点统筹节奏与动作衔接。展开各镜对照原文，点击「采用整段草案」即可一起更新。
- 可以填写创作要求，勾选想参考的本镜视频版本。DeepSeek 会结合本镜文字和图片、所选版本的开头、中段、结尾画面及相邻镜头起草。点击「预览镜头草案」逐项对照原文，点击「采用草案」将所选范围写回本镜。[百炼 DeepSeek 图像输入说明](https://help.aliyun.com/zh/model-studio/deepseek-api)
- 项目已有剧本时，可在「剧本与简报」点「按此剧本规划片段」。新剧本可以直接粘贴到「创作简报或剧本」。在「分镜工作台 → 片段与分镜」可以看到每段包含的镜头。点段内任一镜头的「生成片段」按钮，核对时间码、参考图和台词后，即可一次生成整段。
- 片段原片可在「版本 → 播放整段」查看。工作台同时按计划时间码在本地剪出各镜的视频版本，供单独选择、配音和合成。旧项目按已有镜头顺序、时长和参考图分组，已有视频可继续选用。历史任务中的整片试拍也可继续播放。
- 在「片段与分镜」点击「前插片段」或「后插片段」，选择视频模型和该模型支持的片段时长，勾选人物、场景和道具。支持超过 10 张，也可搜索后点「全选当前结果」。剧情可以留空。DeepSeek 会结合全部选图、两侧分镜和已有的衔接画面构思剧情，为每项素材安排出场。点「预览追加片段」可查看每镜的资产和提示词，确认后导入当前项目。生成这段视频时，超出所选模型原图上限的参考素材会编入图表，整段仍由万相一次生成。
- 点击分镜卡右下角的垃圾桶，确认框会勾选该镜头。可以再勾选其他镜头，点击「删除所选镜头」一起移除。之后合成成片会使用剩余镜头。
- 在镜头详情填写角色台词或旁白，点「生成配音」选择自己的音色或系统音色，在工作台对话中确认。完成后可逐镜试听。分镜配音跟随镜头排序，短句读完后留白，长句在合成时加快以适配镜头时长。修改台词后可重新生成这一镜。[百炼语音合成](https://help.aliyun.com/zh/model-studio/token-plan-speech-synthesis)
- 在分镜序列旁点「生成配乐」，调整描述里的风格、情绪和乐器，再点「开始生成」。也可从「合成成片 → 音轨与音量」进入。首次使用点「配置配乐密钥」，填写已开通 MiniMax 音乐生成的腾讯云 TokenHub API Key。保存后会回到刚才的配乐描述。工作台只提交配乐描述，下载结果后即可试听。历史版本可在「任务与导出」试听和保存。[腾讯云 MiniMax 音乐生成](https://cloud.tencent.com/document/product/1823/135323)
- 正式成片使用每个镜头选中的视频版本。预演允许混用视频、参考图和镜头名卡。在「音轨与音量」可选择分镜配音或导入整段旁白，也可导入本地配乐（WAV、MP3、M4A）。原声、配乐、旁白可分别调音量。要替换视频自带的人声和音乐，点「静音原声」后合成。配乐覆盖全片，整段旁白从片头播放一次。开始导出后项目会记住音量和旁白来源。字幕可嵌入画面，也会另存 SRT。

在「镜头详情 → 高级」展开前后镜参考，可以核对相邻镜头与视频版本。生成片段时，DeepSeek 会参考前段已有视频的开头、中段和收尾画面及已用提示词，补充片段衔接。段内各镜的画面、运镜、已有提示词和台词会按时间码合并到同一份万相请求。

跨片段续拍时，先在上一片段的最后一镜选用视频，再在当前片段点「接上一片段尾帧」。下一片段的首镜也有选用版本时，按钮显示「接前后片段首尾帧」。确认窗口列出切点画面、段内时间码和全段参考图。选入资产图时，万相同时参考资产与衔接画面，切点构图可能略有变化。仅有衔接图时，万相使用固定首帧或首尾帧。

单独重拍时，选中分镜卡，点「生成片段」上方的「生成当前分镜」。可以填写本次微调要求，并分别勾选「前镜尾帧」和「后镜首帧」，核对相邻分镜当前选用版本的画面。两项可同时勾选，也可留空。本镜资产图会随请求一同发送。仅选后镜首帧时，它用于参考收尾构图。搭配资产图或音色时，所选衔接帧也作为参考图。万相单次最短生成 2 秒，1 秒分镜按 2 秒生成，本机将完整动作和音轨加速回填为 1 秒。结果加入当前分镜的「版本」，合成成片时可选用新版本。[万相视频接口说明](https://help.aliyun.com/zh/model-studio/wan3-video-generation-api-reference)

在「分镜工作台 → 分镜序列」点击「合成成片」，可以为每个镜头单独选版、试看，或为缺少视频的镜头导入 MP4。点「开始合成」后，工作台按当前分镜顺序和时长在本机拼接。每次合成单独保存，在「任务与导出」可播放、查看所用版本或保存 MP4 和 SRT。

## AI 自动剪辑

在「分镜工作台 → 合成成片」选择要使用的视频版本，展开「AI 自动剪辑」。选择自然叙事、紧凑快剪或舒缓留白，按需填写目标秒数和剪辑要求。例如，拜年片可以要求「控制在 15 秒，开头先给人物反应，结尾保留完整祝福」。点「生成剪辑方案」后，工作台在本机提取带时间码的画面、画面突变、黑场和静音位置，连同剧本交给现有的 DeepSeek 创作会话。这个步骤使用百炼套餐额度。

在对话或「任务与导出」点「预览剪辑方案」。可以用素材原声连播剪点，调整入点、出点、片段顺序和字幕，也可以移除或补回片段。「保存方案」支持下次接着改。「导出剪辑成片」按这份时间线在本机生成 MP4 和 SRT，沿用合成窗口的音轨设置。剪辑方案和导出记录单独保存，原分镜及其视频版本可以继续使用。

在原对话里要求改剪后，再点「预览剪辑方案」会显示最新的对话剪点和方案版本号。预览窗口已打开时可点「刷新方案」。要对照自己保存过的版本，点「载入上次手动剪点」。

## 用自己的音色朗读台词

在「镜头详情 → 生成配音 → 添加我的音色」录制或导入一段自己平时说话的声音。可以说任意内容，建议 10–20 秒，包含至少 5 秒连续清晰的单人说话声。已有本镜本地录音也可选作样本。试听后点「创建音色」，工作台会使用「套餐设置 → 我的音色」里的北京地域常规百炼 Key 将样本直接提交给百炼音色复刻接口。此前配置的同账号常规 Key 可继续使用。[百炼音色复刻指南](https://help.aliyun.com/zh/model-studio/voice-cloning-user-guide)

音色就绪后可在不同项目和镜头重复选择。每次点「开始配音」，千问使用本镜台词与音色编号生成新的语音，使用同账号北京地域的 Token Plan Key。合成时在「音轨与音量 → 旁白来源」选择「分镜配音」，即可把每句台词配到对应镜头。视频自带对白时可调低或静音视频原声。[百炼套餐语音合成](https://help.aliyun.com/zh/model-studio/token-plan-speech-synthesis)

## 人物、场景与道具资产

在「资产库 → 音色 → 添加音色」录制或导入人物的声音。新建音色会在本机保存最多 15 秒的样音，可以直接试听。在「资产库 → 人物」打开人物图，点「编辑」，选择「人物默认音色」并保存。同一个音色和人物都可以跨项目使用。

「生成片段」会带出段内所选人物的默认音色。「快速出片」在选入人物素材后也会列出角色。可以为本次生成换音色、选择「万相自动」，或用「添加说话人」给画外音选声。多人对话逐行填写，例如「小林：我们走吧。」和「阿晴：等一下。」。万相参考样音演绎剧本里的新台词。单次可参考 5 种音色，样音总长最多 15 秒，工作台会自动截取。系统音色和缺少本机样音的旧音色首次使用时通过套餐合成短样音。配置同账号北京地域的常规百炼 Key 后可直接上传已保存的样音。[万相视频接口](https://help.aliyun.com/zh/model-studio/wan3-video-generation-api-reference) · [万相对白与音色提示词](https://help.aliyun.com/zh/model-studio/wan3-video-generation-prompt-guide)

1. 打开「资产库 → 生成资产图」，选择人物、场景或道具，填写名称和画面描述，选择横幅、竖幅或方形。可以沿用当前项目的视觉风格。千问在映格的创作对话中生成一张 PNG，完成后自动加入资产库。已有图片可通过「导入图片」加入。
2. 在「分镜工作台」选中镜头，在「镜头详情 → 本镜参考图」点击「选择资产图」，勾选需要的人物、场景或道具，再点击「应用到镜头」。同一资产可用于多个项目和镜头。
3. 一个片段中重复引用的图片只占一个参考位，图片按首次出现顺序编号。剧本使用超过十张不同图片时，会将素材安排到多个片段。续拍时，如果加入衔接画面超过十张，最后两到三张资产图会横向并排，提示词逐一注明名称与位置。

在资产库中可以按类别和名称查找图片。打开图片可编辑名称和描述、保存到本机、归档或恢复。归档后，已引用的镜头仍可使用该图。移除所有镜头引用后可以永久删除。

在「视频库」按项目、视频类型或镜头名称找片，点封面可预览，点星标可加入「我的收藏」。分镜版本、片段原片和导出成片都从本机读取。点「删除」会列出受影响的版本和剪辑方案，确认后移除对应的 MP4。删除正在使用的版本后，该分镜需要重新选版。

点「多选」后可逐个勾选视频，也可用「全选当前结果」选中符合筛选条件的所有视频，包括尚未展开的卡片。切换项目或搜索条件会保留已勾选的视频。点「删除所选视频」核对清单、文件总大小和分镜引用，再确认批量删除。

## 模型与本机数据

| 用途 | 模型 | Token Plan 接入地址 |
|---|---|---|
| 剧本、分镜和提示词 | deepseek-v4.1-flash，也可选择 1017、1214 快照 | https://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode/v1 |
| 人物、场景与道具资产图 | qwen-image-3.0-pro | https://token-plan.cn-beijing.maas.aliyuncs.com/api/v1/services/aigc/multimodal-generation/generation |
| 视频、分镜和多镜头片段 | wan3.0-video、happywan | https://token-plan.cn-beijing.maas.aliyuncs.com/api/v1/services/aigc/video-generation/video-synthesis |
| 视频任务查询 | 使用提交后返回的 task_id | https://token-plan.cn-beijing.maas.aliyuncs.com/api/v1/tasks/{task_id} |

在「套餐设置 → 默认视频模型」选择 Wan 3.0 或 HappyWan，保存后即可使用同一把北京地域 Token Plan Key。也可以在生成当前分镜、生成片段、整片试拍的确认窗口或快速出片页单独选模型。新剧本和快速出片按所选模型规划，Wan 3.0 每段最多 30 秒，HappyWan 每段最多 45 秒。继续任务会沿用创建时的模型。生成的分镜可在「版本」中查看模型名称。[百炼视频接入](https://help.aliyun.com/zh/model-studio/token-plan-video-generation) · [HappyWan 视频生成 API](https://help.aliyun.com/zh/model-studio/happywan-video-generation-api-reference)

百炼将套餐模型调用限定在编程工具或智能体的交互会话。映格通过 Qwen Code 的 ACP 接口承载交互会话，并使用项目级 Slash Command 执行用户发起的任务。消耗按套餐 Credits 计算，实际用量见百炼订阅页面。[百炼使用范围](https://help.aliyun.com/zh/model-studio/token-plan-permissions-and-usage) · [视频接入](https://help.aliyun.com/zh/model-studio/token-plan-video-generation) · [Qwen Code 配置](https://help.aliyun.com/zh/model-studio/qwen-code)

图像生成使用同一把北京地域套餐密钥。接口返回的原图会保存到本机，图片下载中断时可在原任务中继续下载。[百炼图像生成接口](https://help.aliyun.com/zh/model-studio/token-plan-image-generation)

默认数据目录是程序旁的 workspace-data。目录内的 studio.sqlite3 保存项目，media 保存素材，runs 保存任务及云端任务编号，exports 保存 MP4 与字幕。providers.json 记录非敏感模型配置。token.dpapi 只用于当前 Windows 账户。也支持通过 BAILIAN_TOKEN_PLAN_API_KEY 环境变量提供套餐密钥。

## 开发

运行 `python app.py` 打开桌面窗口。运行 `python app.py --serve --port 8765` 可在本机浏览器中测试同一界面。使用 `--data-dir` 指定独立项目目录。前端使用原生 JavaScript 模块，直接修改 web 目录即可。模型交互逻辑位于 studio/agent.py 和 studio/wan_tool.py。

Windows 桌面版使用 `python -m PyInstaller desktop.spec` 打包到 dist。用这份配置构建的程序会在启动时解包 Python 模块，后续更新 EXE 时可以继续完成当前导出。运行 `python tests/check_packaged_update.py "dist/映格分镜工作台.exe"` 可用本地测试视频验证这一场景。

示例的四张画面位于 web/demo。它们来自内置图像生成工具制作的同一张四格摄影分镜。分镜描述和各镜头提示词也保存在样例项目中。

<details><summary>样例参考图与原始图像生成提示词</summary>

[雨巷街角](web/demo/alley.jpg) · [推门入店](web/demo/door.jpg) · [咖啡萃取](web/demo/espresso.jpg) · [靠窗片刻](web/demo/window.jpg)

```text
Use case: photorealistic-natural. Asset type: a single full-bleed director's four-frame contact sheet for a small film set at 'Rain Alley Coffee', to be used in a storyboard editor. Exactly 2 equal columns by 2 equal rows of panoramic 16:9 photographs, perfect straight dividing line halfway in both directions, absolutely no gutters/borders/labels/letters/logos/graphics. Full canvas 16:9 landscape, ideally 2048x1152. A coherent quiet contemporary Shanghai side-street cafe, rainy late afternoon, premium independent documentary with Kodak film grain, tactile wood, muted jade shadows and warm pools of amber tungsten light. TOP LEFT hero: seen from across a narrow wet old lane at blue hour, a wide straight-on establishing shot of a tiny walnut-framed glowing amber cafe frontage, left half glazed window with coffee counter, right half inviting wood entrance and small awning, rain-soaked pavement reflects warm interior, foliage at right, visually lush, artful architectural composition, no lettering. TOP RIGHT: close-up from inside the same cafe, a real hand pushing open the honey-colored wooden and glass door, light and rain droplets on glass. BOTTOM LEFT: cinematic tight macro shot of dark espresso pouring in two streams from a brass espresso machine into a small ivory porcelain cup. BOTTOM RIGHT: quiet medium composition of the same steaming ivory cup on a walnut windowsill with rain-streaked glass and out-of-focus green trees, window light and soft warm highlights. Four physically distinct camera setups, natural authentic photography. Every panel fills its entire quadrant.
```

</details>
