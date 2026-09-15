import os
import qbittorrentapi


qbit_host = os.environ.get("QBIT_URL") or os.environ.get("QBIT_HOST")
qbit_username = os.environ.get("QBIT_USERNAME")
qbit_password = os.environ.get("QBIT_PASSWORD")
missing = [
    name
    for name, value in (
        ("QBIT_URL or QBIT_HOST", qbit_host),
        ("QBIT_USERNAME", qbit_username),
        ("QBIT_PASSWORD", qbit_password),
    )
    if not value
]
if missing:
    raise SystemExit(f"请设置环境变量: {', '.join(missing)}")

qbt = qbittorrentapi.Client(
    host=qbit_host,
    username=qbit_username,
    password=qbit_password,

)

qbt.auth_log_in()


for torrent in qbt.torrents_info():

    # 判断 seeder 是否小于 peer，且活跃时间不超过 6 小时
    if torrent.num_seeds < torrent.num_leechs:
        if hasattr(torrent, 'time_active') and torrent.time_active > 6 * 3600:
            print(f"跳过 reannounce: {torrent.name}，active time={torrent.time_active}s 已超过 6 小时")
            continue

        try:

            torrent.reannounce()
            print(f"Reannounce:\t({torrent.progress * 100:.2f}%)\t{torrent.name}")

        except Exception as e:

            print(e)
