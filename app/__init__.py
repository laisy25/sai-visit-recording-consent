"""拜访录音告知同意闸门（S5-SAI-023）。

模块划分：
  config    — 全部配置来自环境变量
  models    — 9 张表（含统一字段与部分唯一索引）
  detection — 纯函数：前 N 秒告知话术检测（词表/窗口可配置）
  consent   — 同意登记、撤回级联（破坏性清理）、补证恢复
  recording_flow — 上传闸门（412）、任务状态机、录音删除
  minutes   — 纪要生成与复核队列
  storage   — S2-FILE 对象存储桩
  audit     — S2-AUDIT 写入桩
  api       — FastAPI 路由
"""

__version__ = "1.0.0"
