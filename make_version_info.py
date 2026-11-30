"""Exe ke Properties > Details (company, version) - antivirus ko 'unknown' exe kam lagti hai."""
from version import VERSION

v = tuple(int(x) for x in (VERSION.split(".") + ["0", "0", "0"])[:4])
open("version_info.txt", "w", encoding="utf-8").write(f"""VSVersionInfo(
  ffi=FixedFileInfo(filevers={v}, prodvers={v}, mask=0x3f, flags=0x0, OS=0x40004, fileType=0x1, subtype=0x0, date=(0, 0)),
  kids=[
    StringFileInfo([StringTable('040904B0', [
      StringStruct('CompanyName', 'FxSignalBot'),
      StringStruct('FileDescription', 'FxSignalBot - Telegram signals to MetaTrader 5'),
      StringStruct('FileVersion', '{VERSION}'),
      StringStruct('InternalName', 'FxSignalBot'),
      StringStruct('OriginalFilename', 'FxSignalBot.exe'),
      StringStruct('ProductName', 'FxSignalBot'),
      StringStruct('ProductVersion', '{VERSION}')])]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
""")
print("version_info.txt", VERSION)
