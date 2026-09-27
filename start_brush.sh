#!/usr/bin/env bash
# Retired: the web service is the only owner of brush scheduling.
echo 'start_brush.sh 已停用。请先运行 ./start_web.sh，再使用 python3 -m webapp brush start 或 brush run。' >&2
exit 2
