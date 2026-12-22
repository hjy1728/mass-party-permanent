# Music Assistant - Party Permanent QR

一个 [Music Assistant](https://www.music-assistant.io/) 自定义插件，为「派对模式」提供**永久有效的点歌二维码 / NFC 地址**，并附带一个独立的**访客点歌广场**网页。

## 解决什么问题

MA 派对模式（Party plugin）的访客二维码默认每 8 小时刷新一次，不适合打印成贴纸或写进 NFC 标签。本插件为 `party_guest` 用户签发一枚**长期有效、不限使用次数**的 join code（默认 100 年，到期前自动续期），让二维码永久不变。

同时提供两套 NFC/二维码：

| 模式 | 地址 | 权限 | 网络 |
|---|---|---|---|
| **主人** | MA 局域网根地址，如 `http://192.168.1.100:8095` | 完整 MA 控制台（全权限） | 仅局域网 |
| **访客** | 外网地址 + `/assets/party_plaza.html?join=<永久码>` | 点歌广场（榜单/歌单/搜索/点歌/队列，非全权限） | 外网可用 |

## 功能

- **永久访客码**：后台自动续期，重启 MA 不变，二维码无需重做
- **点歌广场**：访客扫码/碰 NFC 后打开独立网页，可浏览排行榜、广场歌单、各平台热歌、搜索歌曲、一键点歌、查看播放队列
- **主人免密**：主人贴纸仅写内网地址，不留任何 token，依赖浏览器已登录态
- **配置页直显**：插件配置页直接显示两套完整地址、二维码图片和用法说明
- **贴纸备注台账**：`stickers.json` 记录每张贴纸的名字/位置/备注

## 安装

### 1. 放置插件

把本仓库目录放到 MA 的 `providers` 目录下，命名为 `party_permanent`。

Docker Compose 示例（把宿主机目录挂载到容器内 `music_assistant/providers/party_permanent`）：

```yaml
services:
  mass:
    image: ghcr.io/music-assistant/server:latest
    volumes:
      - /path/to/your/mass/config:/data
      - /path/to/your/providers/party_permanent:/app/venv/lib/python3.14/site-packages/music_assistant/providers/party_permanent
```

> 容器内 Python 版本路径按你实际使用的镜像调整（如 `python3.13`、`python3.14`）。

### 2. 启用插件

重启 MA，在「设置 → 插件」中启用 **Party Permanent QR**。

### 3. 配置地址

在插件配置页填写两个根地址（都只填根地址，不带 `/?join=` 或路径）：

- **主人地址（base_url）**：局域网地址，如 `http://192.168.1.100:8095`
- **访客外网地址（guest_base_url）**：你的外网反代地址，如 `https://ma.example.com`

插件会自动为访客地址补上 `/assets/party_plaza.html?join=<永久码>`，并生成对应二维码。

### 4. 前提

- 需启用 MA 的 Party 插件及其 **Enable Guest Access via QR Code**（否则 MA 会撤销访客码）
- 访客点歌广场依赖一个支持 `music/browse` 的在线音乐 provider（如 LX Music Server / lxmusic），页面会在连接时自动发现它
- 外网访问需已配置好反代并指向 MA 的 Web 服务

## 使用 NFC 贴纸

用手机安装 NFC Tools（Android / iOS）：

1. 「写入」→「添加记录」→「URL/URI」
2. 主人贴纸填配置页显示的「主人 NFC 地址」
3. 访客贴纸填配置页显示的「访客 NFC 地址」
4. 贴近贴纸写入

也可以直接打印配置页显示的二维码。

> 主人免密前提：主人手机此前用同一浏览器登录过 MA（登录态存于浏览器 localStorage，30 天内使用会自动续期；清缓存或换设备后需重新登录一次）。

## 产物文件

插件运行后在 `<MA配置目录>/party_permanent/` 生成：

| 文件 | 用途 |
|---|---|
| `owner_link.txt` / `owner_qr.png` | 主人地址与二维码（局域网全权限） |
| `guest_link.txt` / `guest_qr.png` | 访客点歌广场地址与二维码 |
| `status.json` | 当前两套地址、访客码、过期时间 |
| `stickers.json` | NFC 贴纸备注台账（按需创建） |

插件启动时还会把 `party_plaza.html` 同步到 MA 前端的 `assets/` 目录，供 `/assets/party_plaza.html` 访问；升级 MA 后插件重启会自动重新同步。

## 工作原理

1. 插件调用 `auth.generate_join_code` 为 `party_guest` 签发 `max_uses=0`、超长有效期的 join code，Party 插件的 `get_party_url()` 会复用它。
2. 后台任务定期（默认 24h）检查，剩余有效期不足或 code 被撤销时自动重签。
3. 访客点歌广场用 join code 经 `auth/join_code/exchange` 换取访客 token，再调用 `music/browse`、`music/playlists/playlist_tracks`、`music/search`、`party/add_to_queue`、`player_queues/items`，全部在访客 scope 权限内。

## 卸载

从 MA 配置中移除插件实例、删除挂载目录并从 compose 移除对应行，重启 MA 即可。插件卸载时不会撤销已签发的 join code。

## 许可证

MIT
