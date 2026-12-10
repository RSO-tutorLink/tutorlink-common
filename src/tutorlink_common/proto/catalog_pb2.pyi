from google.protobuf.internal import containers as _containers
from google.protobuf import descriptor as _descriptor
from google.protobuf import message as _message
from collections.abc import Iterable as _Iterable
from typing import ClassVar as _ClassVar, Optional as _Optional

DESCRIPTOR: _descriptor.FileDescriptor

class GetTutorOfferRequest(_message.Message):
    __slots__ = ("tutor_id",)
    TUTOR_ID_FIELD_NUMBER: _ClassVar[int]
    tutor_id: str
    def __init__(self, tutor_id: _Optional[str] = ...) -> None: ...

class TutorOfferReply(_message.Message):
    __slots__ = ("exists", "subjects", "price_per_hour", "display_name")
    EXISTS_FIELD_NUMBER: _ClassVar[int]
    SUBJECTS_FIELD_NUMBER: _ClassVar[int]
    PRICE_PER_HOUR_FIELD_NUMBER: _ClassVar[int]
    DISPLAY_NAME_FIELD_NUMBER: _ClassVar[int]
    exists: bool
    subjects: _containers.RepeatedScalarFieldContainer[str]
    price_per_hour: float
    display_name: str
    def __init__(self, exists: _Optional[bool] = ..., subjects: _Optional[_Iterable[str]] = ..., price_per_hour: _Optional[float] = ..., display_name: _Optional[str] = ...) -> None: ...
