# 海信 E7N Pro：控制方法与 Home Assistant 集成

## 结论：E7N Pro 用哪条路

E7N Pro 是 **VIDAA** 智能电视（国内与爱家 App 配套）。爱家添加家电时会提示打开蓝牙，那是配网扫描，**电视设置里通常没有蓝牙 MAC，遥控也不用填它**。按键走电视自己的 MQTT `:36669`，topic 身份是集成保存的客户端 id（`{uuid}$his$……_vidaacommon_001`），不是电视的 Wi‑Fi MAC。

| 通道 | 何时出现 | 是否适合 HA |
|---|---|---|
| **机内 MQTT `:36669`（TLS）** | 电视开机或网络待机 | **按键和状态。** 动态客户端 id 配对，屏幕上的 4 位数字换成 access token 后再发 `KEY_*`，QoS 0 |
| 爱家云 `pushRemoter` / `devices/execute` | 手机 App 远程 | 要账号 token，不适合本地集成 |
| 爱家「打开蓝牙」 | 添加空调等家电 | 不是 E7N 遥控，集成不再要求蓝牙地址 |
| HiConnect UDP `229.x.x.x` + TCP/AES | 爱家同网发现/家电控制 | 家电通用栈，本集成不走 |
| 红外 `TRANSMIT_IR` | 手机有红外 | 不走手机红外；每台电视可把开机设成 HA 的 **button** 或 **remote.send_command** |
| Wake-on-LAN | 部分机型网络待机 | 开机方式选「网络唤醒」且填了 Wi-Fi MAC 时使用 |

爱家 APK 里的 `sendKeyByMqtt`、`tryPushLocalRemoter`、`{"key":"KEY_POWER"}` 与 VIDAA topic

```text
/remoteapp/tv/remote_service/<identity>/actions/sendkey
payload: KEY_POWER          （VIDAA 原文；JSON {"key":"KEY_POWER"} 是爱家云格式）
```

`<identity>` 必须是动态客户端 id（`{uuid}$his$……_vidaacommon_001`），而且要和这次 CONNECT 的 client id 相同。`HomeAssistant` / `hisenseservice` 是旧固件的账号，E7N Pro 即使用它连上，也不会执行按键。

配对密码（时间戳算出来的 MD5）只负责连上 broker。电视弹出 4 位数字后，把数字交给 `hisense_e7n.submit_code`。电视随后下发 `accesstoken`，集成用这个 token 当密码重新连接，这时按键才会生效。QoS 仍是 0：QoS 1 的发布会被电视丢掉。

E7N Pro（以及同代 E7N / E7NQ Pro）固件在 2024 之后通常还要：

1. **动态 MQTT 用户名/密码**（由客户端 UUID + 时间戳算出，旧账号 `hisenseservice` / `multimqttservice` 会 rc=5）
2. **爱家手机配对不需要 PIN。** 电视第一次授权这个 HA 客户端时，可能在屏幕上显示 4 位数字
3. TLS 上的客户端证书（很多机器只检查「有证书」；严格固件才要官方 VIDAA/爱家证书）

## 集成做什么

`custom_components/hisense_e7n`（1.29.2 起 MQTT 断开时 `remote` 仍可接收 `remote.send_command`，音量键发出后截图校准改到后台，避免下一键一直等待；1.29.1 起内置音箱调音量：目标与当前相差小于 3 时连发 3 次音量键，相差大于 3 时先发 1 次并识别当前音量，再补发剩余次数，全部发完后截图校准；1.29.0 起 `media_player` 可切换音源「内置音箱 / HDMI eARC」。每次调音量后截图，裁出上方音量条发给 RapidOCR：读到数字是内置音箱并用该数字做 Sony 同款音量滑块；读到 `HDMI eARC`、或既没有 `HDMI eARC` 也没有数字，则是 HDMI eARC，仍用音量 +/-。eARC 下这次截图既没有 `HDMI eARC` 也没有数字时，再用选项里的音量按钮补发一次。音量按钮不再直接替代 LAN 音量键。1.28.0 起 `media_player` 对齐官方 Sony Bravia：实体名跟设备名，状态只有开/关，输入源列表不含应用，应用从媒体浏览器 Applications 打开；1.27.1 起选项菜单直接带上「静音识别」标签，避免翻译缓存未更新时该行空白；1.27.0 起静音与取消静音后截图，POST 到 OpenCV `/match` 识别 `mute.jpeg` 作为静音反馈；1.26.0 起增加 TCL 同款 RapidOCR 输入源识别，遥控器接受 Sony IRCC / HomeKit 键名，`media_player.source` 只回报 `source_list` 原名；1.25.10 起点击浏览媒体打开应用走本机语音 ``打开{应用名}``（``/..pushwechatvoice``，与信号源/识图相同）；不再 POST ``/..pushsmartju``（聚好看推片，电视会提示播放失败）也不再把 Android 包名丢给 MQTT ``launchapp``；1.25.8 起浏览媒体兜底图标改为爱家「我的应用」里的电视预装应用（海信爱家/微信电视/媒体中心等），不再用「热门精选」的云视听；1.25.7 起 `login4TV` 补 `sid`，栏目 license 缺省 `-1`；1.25.6 起选项页显示「爱家：未登录」或「爱家：账号（已登录）」；`login4TV` 把 `token` 放进查询/表单以换 license，并请求 `custom/name/get` 拉 `mqttAppNameList`；1.25.5 起 `getExtendState` 带上设备已有的 `comModuleId` 和 `header.payloadVersion`，栏目改走门户签名的 GET；`wifiId` 是电视网卡 ID（MAC 去冒号），不是路由器 Wi-Fi 名；1.25.4 起用配置里的电视 MAC / 设备 ID 末 12 位补 `wifiId`，`login4TV` 失败会记进日志，IoT 的 errorDesc 不再被当成成功；1.25.3 起登录后会再拉设备详情/`getExtendState` 解析 `mqttAppNameList`（含 name/value 状态表），栏目请求带 `wifiId` 并记下 HTTP 摘要；1.25.2 起选项里提交爱家账号后令牌立刻写入正在运行的集成，「浏览媒体」不再把登录提示当成可播放应用；1.25.1 起更多信息始终有「浏览媒体」；1.25.0 起可登录爱家账号拉取「我的应用」云栏目；1.24.2 起不再把 VIDAA MQTT `applist` 当成爱家列表。布局仍对齐 TCL `tcl_tv`：`HisenseTvHub` + `entry.runtime_data`，选项流草稿/保存，选项表单页脚「返回 | 提交」，输入源菜单页脚「返回 | 保存」）：

- `media_player`：与官方 Sony Bravia 一样不另起实体名（`_attr_name = None`，`device_class: tv`）。状态只有开/关。开关、音量、静音、自定义/HDMI 输入源、播放/暂停/停止、上一台/下一台、**浏览媒体**。已安装应用不出现在输入源列表：在 **媒体浏览器 → Applications** 打开，或用 `play_media`（`media_content_type: app`）。**打开应用**走爱家本机语音「打开{应用名}」（`/..pushwechatvoice`；Android 包名不再走 `/..pushsmartju` 或 MQTT `launchapp`）。爱家「电视应用 → 我的应用」在配置流/选项里登录爱家账号后，从云端栏目（`getTvColumnList` / `mqttAppNameList`）填充；没登录或栏目为空时浏览媒体仍在，目录里是一句提示而不是 HA 的「没有项目」。`hisense_e7n.launch_app` 仍可按包名打开。**关机后开机按这台电视自己的开机方式**（按钮、红外遥控或网络唤醒），不指望爱家 `KEY_POWER`。`sound_mode` 可在「内置音箱」和「HDMI eARC」之间切换（本机语音，与信号源同一口）。内置音箱模式提供 Sony 同款音量滑块，音量值来自音量条上的数字。滑块或音量加减的差值小于 3 时连发 3 次音量键；大于 3 时先发 1 次识别当前音量，再按目标补发剩余次数。全部发完后截图校准。HDMI eARC 模式仍只有 +/-。1.24.0 那个显示 unknown 的 `select`「我的应用」已删除
- `remote`：与官方 Sony Bravia / TCL 一样不另起实体名（`_attr_name = None`，沿用设备名和 remote 平台默认图标）。发送 `KEY_*`（可用 Universal Remote Card）；也接受 HomeKit / Sony IRCC 别名（`arrow_up`、`Confirm`、`Return`）。关机状态下的电源键走同一套开机方式。MQTT 断开时实体仍保持可用，避免 Home Assistant 把 `remote.send_command` 直接丢掉。爱家遥控页上的键（电源、音量、截屏、信号源、AI识图、方向键等）**不会**建成 `button` 实体，仍可通过 `remote.send_command` / `hisense_e7n.send_key` / 自定义输入源宏调用。升级后会删掉旧版留下的 `button.*`。iOS 控制中心遥控器走 media_player 的 `homekit_tv_remote_key_pressed`，不要把 `remote.*` 加进 HomeKit。
- 配置流：先填 IP（连接），再选开机方式，再可选音量加减实体，最后可选登录爱家账号（手机号+密码，密码不保存）。不需要蓝牙地址。若电视屏幕弹出 4 位数字，调用 `hisense_e7n.submit_code`
- 选项（对齐 TCL）：草稿菜单「连接 / 开机 / 音量按钮 / 输入源 / 输入源识别 / 静音识别 / 爱家账号 / 保存」。子表单页脚左侧「返回」、右侧「提交」；**输入源**菜单行只有添加/修改/删除/调整顺序，页脚**左侧「返回」（plain）**、**右侧「保存」（filled）**，不是「提交」。页脚脚本在 `frontend/`，启动时自动安装到 `config/www/hisense_e7n/`（`/local/hisense_e7n/`）。**集成包内不再有 `www/`**（Windows 上 HA 占用该目录会导致无法覆盖更新）。若旧版 `custom_components/hisense_e7n/www` 删不掉，先**停止 Home Assistant** 再删，然后拷新版本。升级后请**硬刷新 HA 前端**。输入源可隐藏、单独设置间隔、用本集成按键或 HA `button.*` 组成序列（勾选 → 重复次数 → 可再加一组），并拖动排序
- `iot_class: local_push`：按键仍走机内 MQTT / LAN；爱家登录只用于拉「我的应用」列表

## 安装

1. 把整个 `custom_components/hisense_e7n` 拷到 Home Assistant 的 `config/custom_components/`。
2. 重启 Home Assistant。
3. **设置 → 设备与服务 → 添加集成 → Hisense E7N Pro**。
4. 电视保持开机，填 IP。**不用找蓝牙 MAC。** Wi‑Fi MAC 可以留空，只在要用网络唤醒时再填。
5. **开机方式**按这台电视选择。爱家 App 无法开机。
   - **按钮、开关或脚本**：选一个能物理打开电视的实体（智能插座、辅助按钮、脚本）。
   - **红外遥控**：选一个 `remote` 实体（Broadlink、ESPHome、Harmony），并填写它里面保存的开机指令名，例如 `power`。Harmony 还可以填设备名。
   - **网络唤醒**：填写电视 Wi-Fi MAC。
6. 爱家手机配对不需要 PIN。若 HA 通知「电视屏幕上出现了 4 位数字」，那是电视在授权这个新遥控，把数字填进服务 `hisense_e7n.submit_code`。
7. **爱家账号**（可选）：填手机号和密码，用于拉取「电视应用 → 我的应用」。密码不写入配置，只保存 access/refresh token。已添加的电视可在选项里补登。只支持密码登录；若爱家只能短信登录，先在 App 里设置密码。
8. 已添加的集成更新后会自己换成新的客户端身份，不用重填蓝牙地址。

HACS：把本仓库加为自定义仓库（类别 Integration）。

## 电视侧准备

- 设置里打开手机遥控 / 网络控制 / 爱家控制
- 给电视做 **DHCP 地址预留**
- 准备一种真正能开机的方式：红外遥控的 `remote` 实体、智能插座、辅助按钮，或网络唤醒 MAC
- Home Assistant 与电视同一二层网络，放行 **TCP 36669**
- 关机走 MQTT `KEY_POWER`；完全断电后只能用上面配置的开机方式

## 服务

```yaml
service: hisense_e7n.send_key
target:
  entity_id: remote.hisense_e7n_pro_remote
data:
  key: KEY_HOME
```

打开应用（列表来自爱家云，打开走本机）：

爱家 APK **不会**向 VIDAA `:36669` 发 `ui_service/actions/applist`。电视应用页的「我的应用」来自登录后的 `getTvColumnList` / `mqttAppNameList`（账号 + `X-Sign-For`）。在配置流或选项里登录爱家后，集成会拉这份列表。更多信息里的「浏览媒体」始终可用；没登录或栏目为空时目录里是提示，不再隐藏该按钮，也不用 HA 默认的「没有项目」。

打开已安装包仍走爱家本机口：

```yaml
service: hisense_e7n.launch_app
target:
  entity_id: media_player.hisense_e7n_pro
data:
  name: 云视听极光
  url: com.ktcp.video
```

有 Android 包名时发 `POST http://<电视IP>:7779/..pushwechatvoice`，正文与信号源/识图相同（`voice: 打开媒体中心`，`msgtype: 6`）。官方网页遥控同网控制也走这个口。不要 POST `/..pushsmartju`（聚好看推片，`msgtype` 2），也不要把包名当 MQTT `launchapp` 的 `url`（这台 E7N 都会提示「播放失败」）。已登录时 `hisense_e7n.refresh_apps` 会重新拉爱家云栏目；未登录时才探测 RemoteNOW 的 MQTT `applist`（E7N 通常无回复）。

爱家遥控页对应关系：

| 爱家按钮 | HA 命令（无 button 实体） |
|---|---|
| 电源 | `remote.send_command` / `KEY_POWER`（电视离线时改走这台电视的开机方式） |
| 音量 − / 静音 / 音量 + | `KEY_VOLUMEDOWN` / `KEY_MUTE` / `KEY_VOLUMEUP` |
| 截屏 | `remote.send_command: screenshot` → 电视上传当前画面，保存到媒体浏览器的 Image upload。同一台电视再次截屏会换掉上一张 |
| 信号源 | `KEY_SOURCE` → 本机语音「信号源」，没有应答再发 `KEY_SOURCE` |
| AI识图 | `smart_image` → 本机语音「识图」，没有应答再发 `functionSmartImage` |
| 设置 | `KEY_CONTROL_CENTER` |
| 方向键 / OK | `KEY_UP` `KEY_DOWN` `KEY_LEFT` `KEY_RIGHT` `KEY_OK` |
| 返回 / 首页 / 菜单 | `KEY_RETURNS` / `KEY_HOME` / `KEY_MENU` |

其它爱家字面量：`KEY_MULTITASK`、`KEY_BRIGHTUP` / `KEY_BRIGHTDOWN`、`KEY_JUBAO`。别名如 `home`、`ok`、`mute` 也可以。完整 `remote.send_command` 命令表（全部 `KEY_*`、别名、输入源宏）见仓库 [README.md](../README.md#remotesend_command)。

## 自定义输入源

电视未必会通过 MQTT 上报完整 HDMI/AV 列表。可在集成选项里用本集成按键和/或 HA 按钮实体自由组合（对齐 TCL）：

1. **设置 → 设备与服务 → Hisense E7N Pro → 配置**
2. 选 **输入源 → 添加输入源**
3. 起名，可选「从输入源列表中隐藏」，并设置按键间隔（默认 **0.1** 秒）
4. 选择 **本集成按键** 或 **按钮实体**，勾选顺序，再填每项重复次数；可继续添加另一组
5. **调整顺序** 可拖动；改完后回到菜单点 **保存**

这与开机后等待信号源菜单就绪不是同一件事。组合里的「信号源」走本机语音 / 本地键，而不是只发 `KEY_SOURCE`。

保存后：

- `media_player` 的输入源列表最前面按你排好的顺序出现未隐藏的名称（不含应用）；选中时按顺序发键
- 隐藏的输入源仍可通过 `select_source` 调用，只是不出现在下拉列表
- 开机后第一次切源会先等本机遥控口（7778/7779）就绪，并重试「信号源」，避免丢掉组合里的第一键
- 已安装应用不出现在 `media_player` 的源列表（与官方 Sony Bravia 相同）。在媒体浏览器 → Applications 打开，或用 `media_player.play_media`（`media_content_type: app`）。`select_source` 仍接受应用名，方便旧自动化
- **输入源识别**：选项里填写 RapidOCR 地址后，MQTT 连上以及切源后截图识别 OSD，匹配结果写入 `media_player.source`。`source` 始终是 `source_list` 原名（HomeKit / Sony 同样要求）。每个输入源可填识别关键字。原始 OCR 文本在属性 `source_ocr`

## 静音状态

VIDAA MQTT 会报静音：主题 `.../platform_service/data/volumechange`（以及 `actions/volumechange`）。载荷里的 `mute` / `mute_status`，或 `volume_type=2` 且 `volume_value` 为 0/1（sehaas），写入 `TvState.muted`，再接到 `media_player.is_volume_muted`。电视离线时该属性为 `None`。本机 HTTP（7778/7779）没有静音状态口；切换静音仍发 `KEY_MUTE`。

选项 **静音识别** 填写 OpenCV 地址后，媒体播放器静音/取消静音、以及遥控器 `KEY_MUTE` 之后会截图，并按下面的方式 POST（模板默认 `mute.jpeg`，阈值默认 `0.8`）：

```bash
curl -X POST "http://192.168.1.1:9004/match" \
  -F "file=@screenshot.jpeg" \
  -F "template_name=mute.jpeg" \
  -F "threshold=0.8"
```

匹配到静音图标则 `is_volume_muted` 为真，否则为假。原始结果在属性 `mute_match`。URL 留空则仍只用 MQTT。

## 添加集成时报「无法连接 36669」

集成会先探测 TCP，再按顺序试：**2024 `VidaaAppAndroidV01` 证书 → 配置里保存的证书 → 爱家 2018 证书 → 自签证书 → 无客户端证书 → 明文**。2018 年的 `remoteclientmobile` 只能订到开关状态。

仍失败时对照报错：

| 提示 | 含义 | 处理 |
|---|---|---|
| 连不上 MQTT 端口 | IP/防火墙/电视未开 | 电视进桌面（不要待机），填电视自己的局域网 IP，HA 与电视同一二层网，打开「手机遥控/网络控制」 |
| 已通端口但没完成 MQTT | 开机未完成 | 等 30 秒后再添加 |
| TLS 握手失败 | 旧 Mosquitto / 缺证书 | 把 `com.hisense.ms.fly2tv.apk` 放到 HA 的 `config/` 目录（集成会解开 `res/6D.p12`），或运行下面的脚本 |
| rc=5 认证被拒 | 用户名密码不对 | 认证模式 `auto`，电视时间/时区正确 |

解证书（私钥不要提交 git）：

```bash
python3 scripts/extract_vidaa_certs.py
```

把生成的 `client.pem` / `client.key` 拷到 Home Assistant 的 `config/hisense_e7n/setup/`，或在添加集成时填写路径。

## 开机为什么不用爱家

电视完全关机后，`:36669` MQTT 不在线，爱家发 `KEY_POWER` 没有落地通道。每台电视在添加或选项里单独保存开机方式。`media_player.turn_on`、遥控器电源键、电源按钮在电视离线时只调用这一种方式，不会按钮和红外一起发（避免按两次把刚打开的电视又关掉）。

| 开机方式 | 实际调用 |
|---|---|
| 按钮、开关或脚本 | `button.press` / `input_button.press` / `switch.turn_on` / `script.turn_on` |
| 红外遥控 | `remote.send_command`，`command` 是指令名列表。可选 `device`（Harmony） |
| 网络唤醒 | 向填写的 Wi-Fi MAC 发 Wake-on-LAN |

调用之后等待电视的 MQTT 起来。

红外示例（Broadlink 里已学习的指令名叫 `power`）：

```yaml
# 集成选项
power_on_mode: remote
power_on_remote: remote.living_room_broadlink
power_on_command: power
```

按钮示例：

```yaml
power_on_mode: button
power_on_button: button.living_room_ir_tv_power
```

## 和爱家云的关系

手机不在家时，爱家走 `https://mobile-aiot.hismarttv.com/mobilemsg/push/v5.3/remoter`。那条路依赖登录态，本集成故意不实现。HA 应放在家里，直连 `:36669`。

## 按键仍无反应

1. 更新到 1.14.0 并重启，然后按「音量+」。方向键走 `http://<电视IP>:7778/<按键>..controller`（不行再试 7779）。信号源、AI识图走本机语音口 `7779/..pushwechatvoice`。截屏保存在媒体浏览器的 Image upload 里，通知标题是「海信截屏」。开关状态仍从 36669 的广播读取。
2. 电视需已开机，和 HA 同一局域网。
3. 若屏幕或 HA 通知里出现 4 位数字：

```yaml
service: hisense_e7n.submit_code
target:
  entity_id: remote.hisense_e7n_pro_remote
data:
  code: "1234"
```

没有这 4 位数字就不用填。爱家手机配对本身不使用 PIN。
