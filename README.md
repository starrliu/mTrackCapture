# mTrack数据收集

本仓库用于收集mTrack平台的小鼠行为学实验的RFID和视觉数据。

## 环境配置

### 系统要求

- **Python**: 3.10 或更高版本
- **.NET SDK**: 8.0 或更高版本（用于构建 RFID 阅读器服务器）
- **硬件设备**:
  - Impinj Speedway RFID 阅读器
  - USB 摄像头

### Python 依赖安装

在项目根目录下执行：

```bash
conda create -n mtrack_collect python=3.10
conda activate mtrack_collect
pip install -r requirements.txt
```

### 构建 ReaderServer

RFID 阅读器服务器需要先编译：

```bash
dotnet build src/rfid/ReaderServer/ReaderServer/ReaderServer.csproj -c Release
```

编译后的可执行文件位于：`src/rfid/ReaderServer/ReaderServer/bin/Debug/net8.0/ReaderServer.exe`

## 软件启动

在项目根目录下执行（Windows）：

```powershell
.\run_gui.ps1
```

### 使用说明

1. 在 GUI 界面中选择 RFID 阅读器配置文件和摄像头配置文件
2. 选择输出目录
3. 设置数据收集时长（秒）和标签数量（Tag Population）
4. 点击 **Start** 开始收集数据
5. 数据会自动保存到输出目录下的会话子文件夹中（格式：`YYYYMMDD_HHMMSS`）
6. 点击 **Stop** 可提前停止收集

收集的数据包括：
- `camera_frames/` - 摄像头帧图像
- `camera.csv` - 摄像头数据（时间戳、帧信息等）
- `rfid.csv` - RFID 标签数据（时间戳、EPC、RSSI 等）

## 配置文件

### RFID 阅读器配置文件 (`config/rfid_config.json`)

```json
{
  "hostName": "impinj-13-f7-dc",
  "antennaPorts": [1],
  "rfMode": 1,
  "searchMode": 6,
  "session": 1,
  "epcLength": 96,
  "epcPrefix": "",
  "epcSuffix": ""
}
```

**配置项说明：**
- `hostName`: RFID 阅读器的主机名或 IP 地址
- `antennaPorts`: 使用的天线端口数组（如 `[1, 2]` 表示使用端口 1 和 2）
- `rfMode`: RF 模式（通常为 1-1002 之间的值）
- `searchMode`: 搜索模式
- `session`: 会话模式
- `epcLength`: EPC 长度（通常为 96）
- `epcPrefix`: EPC 前缀过滤（可选，留空表示不过滤）
- `epcSuffix`: EPC 后缀过滤（可选，留空表示不过滤）

默认配置在`config/rfid_config.json`中，一般只需要根据标签ID修改`epcPrefix`和`epcSuffix`。

### 摄像头配置文件 (`config/camera_config.json`)

```json
{
  "camera_id": 0,
  "width": 1920,
  "height": 1080,
  "fps": 30
}
```

**配置项说明：**
- `camera_id`: 摄像头设备 ID（通常 0 表示第一个摄像头）
- `width`: 视频宽度（像素）
- `height`: 视频高度（像素）
- `fps`: 帧率（每秒帧数）

默认配置在`config/camera_config.json`中，一般只需要根据摄像头设备修改`camera_id`。

## 数据收集步骤

### 1. 标签制作

将标签贴在5 mm厚的泡沫双面胶上，用来减少小鼠皮肤对标签阻抗匹配的干扰。

### 2. 标签ID分配

标签就像是小鼠的身份证，我们需要为每个标签分配一个唯一的ID。为了数据收集过程中误读到与实验无关的标签，我们通常会使用前缀和后缀来过滤掉与实验无关的标签。比如，我们可以以实验日期和实验批次来命名前缀和后缀。假设实验日期是20251207，实验批次是1，那么前缀可以设置为`20251207`，后缀设置为试验批次`0001`。UHF RFID的ID位数通常为96比特，即24位十六进制数。我们可以为这个10个小鼠分配ID：
```
202512070001000000000001
202512070002000000000001
202512070003000000000001
...
202512070009000000000001
202512070010000000000001
```

UHF RFID读写器提供了修改RFID的ID的功能。（发卡器软件：）

### 3. 标签粘贴

将小鼠背部除毛后，将标签粘贴在背部。

### 4. 平台搭建

将天线放在四条边上。

### 5. 数据收集

数据收集前：
1. 检查时间戳同步。在终端中输入如下内容
```
>>> ssh root@impinj-13-f7-dc  #密码: impinj
>>> show network ntp
```
出现`NtpServerStatic1State='Synchronized'`即为同步成功。

2. 试采集，检查是否正确收到了RFID数据和图像数据。

然后，设置好采集时长和保存路径即可开始采集。

### 6. 数据标注

在每个数据文件夹下，应该放置一个`config.json`来标注好收集数据的基本信息：
```json
{
  "tags": {
    "202512070001000000000001": "1",
    "202512070002000000000001": "2",
    "202512070003000000000001": "3",
    "202512070004000000000001": "4",
    "202512070005000000000001": "5",
  },

  "ant_pos": {
    "1": [1167, 1020, 70],
    "2": [1415, 308, 70],
    "3": [699, 44, 70],
    "4": [440, 774, 70]
  },

  "p2m": 0.001
}
```

**配置项说明：**
- `tags`: 标签ID与小鼠ID的对应关系
- `ant_pos`: 每个天线位置的坐标和高度（图像坐标系，单位为像素），需要测量。
  - 高度没那么重要，默认70就行。
- `p2m`: 像素到米的转换比例，需要测量。
