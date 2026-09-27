#!/usr/bin/env bash
# Retired: prevent the old scheduler and web workers from managing the same tasks.
echo 'loop_brush.sh 已停用。刷流、保种、空间管理和自动 reannounce 由网页服务统一调度，请移除旧的定时任务。' >&2
exit 2
