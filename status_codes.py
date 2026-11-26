"""Stable Telegram reply codes and their dashboard-facing descriptions."""

CODEBOOK = {
    105: "名单非空；在面板查看目标",
    106: "名单为空",
    107: "命令帮助请查看面板",
    200: "目标已存在",
    201: "添加成功",
    202: "移除成功",
    203: "LLM 指定用户添加成功",
    204: "LLM 指定用户已存在",
    205: "LLM 指定用户移除成功",
    108: "LLM 指定用户名单非空；详情查看面板",
    109: "LLM 指定用户名单为空",
    400: "请回复一条用户消息后再执行",
    401: "当前账号没有管理员权限",
    403: "命令只能在当前启用群使用",
    404: "目标不存在，或回复消息没有可识别的发送者",
    409: "目标名单达到上限（🤡 名单 5 人；LLM 指定名单 50 人）",
    422: "不能将机器人加入目标名单",
    500: "存储操作失败",
}

CODE_ADD_OK = 201
CODE_ALREADY_EXISTS = 200
CODE_REMOVE_OK = 202
CODE_LLM_ADD_OK = 203
CODE_LLM_ALREADY_EXISTS = 204
CODE_LLM_REMOVE_OK = 205
CODE_LLM_LIST_NONEMPTY = 108
CODE_LLM_LIST_EMPTY = 109
CODE_NOT_FOUND = 404
CODE_NO_REPLY = 400
CODE_UNAUTHORIZED = 401
CODE_WRONG_CHAT = 403
CODE_TARGET_LIMIT = 409
CODE_BOT_TARGET = 422
CODE_LIST_NONEMPTY = 105
CODE_LIST_EMPTY = 106
CODE_HELP = 107
CODE_STORAGE_ERROR = 500
