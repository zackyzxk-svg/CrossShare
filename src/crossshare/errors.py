"""异常类型。"""


class CSError(Exception):
    """可展示给用户的错误。"""


class Cancelled(CSError):
    def __init__(self):
        super().__init__("已取消")
