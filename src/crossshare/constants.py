"""全局常量: 版本号、端口、传输参数。"""


VERSION = "0.4.0"
DEFAULT_PORT = 8765
DISCOVERY_PORT = 47800
PROBE = b"CROSSSHARE_PROBE_V1"
CHUNK = 1024 * 1024          # 单次读写块大小
WORKERS = 4                  # 每个任务的默认并行连接数
MAX_WORKERS = 16
SENDFILE_BLOCK = 4 * 1024 * 1024  # sendfile 每次发送的量, 每块之后更新一次进度
SEGMENT_MIN = 32 * 1024 * 1024  # 大于 2 倍此值的文件分段并行传输
PART_PREFIX = ".crossshare-part-"
