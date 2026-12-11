"""Structured NVIF errors. Code ranges: E1xx = format/verify failures."""


class NvifError(ValueError):
    def __init__(self, code: str, message: str, line: int | None = None):
        self.code = code
        self.message = message
        self.line = line
        detail = f"{code}: {message}"
        if line is not None:
            detail += f" (line {line})"
        super().__init__(detail)


def err(code: str, message: str, line: int | None = None) -> NvifError:
    return NvifError(code, message, line)
