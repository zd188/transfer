# -*- coding: utf-8 -*-
"""
TMF 文档追踪小工具
==================
作用：登录网盘 -> 把 TMF 目录里的所有文件列出来 -> 生成一个 Excel 表格 ->
      和上一次的表格对比出"新增/删除" -> 把新表格上传回网盘。

新手使用步骤：
  1. 安装两个依赖库（命令行里执行）：  pip install requests openpyxl
  2. 把 config_example.py 复制一份、改名成 config.py，填入你自己的信息
  3. 运行：  python 20260713.py     （运行时会让你输入网盘密码）
"""

# ============================================================
#  一、导入需要用到的工具库（每个的作用都写在后面）
# ============================================================
import base64      # 把文字转成 Base64 编码（网盘登录接口要求密码用这个格式）
import glob        # 按"通配符"查找本地文件（用来找上一次生成的历史表格）
import os          # 和操作系统打交道：判断文件在不在、新建文件夹等
import re          # 正则表达式：从文件名里"抠"出日期、版本号这些信息
import sys         # 系统功能：这里只用它在出错时打印提示并退出程序
from datetime import datetime    # 处理日期时间：把时间戳转成"年-月-日"
from getpass import getpass      # 在命令行里安全地输入密码（打字时屏幕不显示）
from pathlib import Path         # 更方便地拼接、处理文件路径

import requests                              # 发送网络请求，访问网盘（需 pip install requests）
from openpyxl import Workbook, load_workbook  # 新建/读取 Excel 文件（需 pip install openpyxl）
from openpyxl.styles import Font              # 设置单元格字体（把链接显示成蓝色下划线）


# ============================================================
#  二、读取你的私密配置（网盘地址、账号、目录等）
#     这些信息都在 config.py 里，主程序本身不含任何私密内容
# ============================================================
try:
    import config    # 尝试导入你自己的 config.py
except ImportError:
    # 如果还没有 config.py，友好地提示怎么创建，然后退出
    sys.exit("❌ 找不到 config.py，请先把 config_example.py 复制一份、改名为 config.py 并填写。")

API_BASE = config.API_BASE.rstrip("/")   # 网盘接口地址（.rstrip("/") 去掉结尾多余的斜杠）
USERNAME = config.USERNAME               # 你的登录账号
FOLDER   = config.FOLDER_PATH            # 要遍历的项目根目录
UPLOAD   = config.UPLOAD_PATH            # 表格要上传到网盘的目录
PREFIX   = config.DOC_PREFIX.lower()     # 已归档文件名前缀（.lower() 转成小写方便比较）
REPOS    = config.REPOS_ID               # 仓库编号（网盘的一个参数）
SAVE_DIR = Path(config.LOCAL_SAVE_DIR)   # 本地保存表格的文件夹
TRIAL    = config.TRIAL_FOLDER           # "临床试验主文件夹"的名字
SITE     = config.SITE_FOLDER            # "临床试验中心特定文件夹"的名字

# 安全检查：网盘地址必须是 https（加密传输）。否则密码可能在网络上被偷看，直接拒绝运行。
if not API_BASE.startswith("https://"):
    sys.exit("❌ 为了安全，网盘地址必须以 https:// 开头，请检查 config.py 里的 API_BASE。")


# ============================================================
#  三、Excel 表格的表头（每一列的名字）
#     生成的表格第一行就是这些列，顺序不能乱
# ============================================================
HEADERS = [
    "中心编号",    # 第 1 列
    "中心名称",    # 第 2 列
    "文件章节",    # 第 3 列
    "文件目录",    # 第 4 列
    "文件名称",    # 第 5 列
    "文件链接",    # 第 6 列
    "文件版本",    # 第 7 列
    "文件日期",    # 第 8 列
    "文件上传日期",  # 第 9 列
    "文件状态",    # 第 10 列
    "文件编号",    # 第 11 列
    "电子版",      # 第 12 列
]
# 为了方便，把几列常用的"位置编号"起个名字（列表下标从 0 开始数）
COL_NAME   = 4    # "文件名称" 在第 5 列，下标是 4
COL_URL    = 5    # "文件链接" 在第 6 列，下标是 5
COL_STATUS = 9    # "文件状态" 在第 10 列，下标是 9
COL_DOCID  = 10   # "文件编号" 在第 11 列，下标是 10


# ============================================================
#  四、和网盘打交道的几个函数（登录、列目录、上传）
# ============================================================

# 登录后要用到的两个"全局变量"（整个程序都能访问）：
session   = requests.Session()   # 一个"会话"，登录后用它继续发请求，能自动保持登录状态
auth_code = ""                   # 登录成功后网盘发给我们的"通行证"，之后每个请求都要带上它


def to_base64(text):
    """把文字转成 Base64 编码。（登录接口规定 pwd 要用这个格式；注意它只是编码，不是加密）"""
    return base64.b64encode(str(text).encode()).decode()


def login(password):
    """用账号 + 密码登录网盘，成功后把'通行证'保存到全局变量 auth_code。"""
    global auth_code   # 声明：下面要修改上面那个全局变量
    response = session.post(
        API_BASE + "/Bussiness/getAuthCode.do",                      # 登录接口地址
        data={"userName": USERNAME, "pwd": to_base64(password), "type": 1},
        timeout=30,     # 最多等 30 秒，超时就报错
    )
    response.raise_for_status()                 # 服务器如果返回错误状态码，这里会报错停止
    auth_code = response.json().get("data")     # 从返回的数据里取出"通行证"
    if not auth_code:                           # 没拿到通行证 = 账号或密码不对
        sys.exit("❌ 登录失败，请检查账号或密码是否正确。")
    print("✅ 登录成功！")


def list_folder(path):
    """列出网盘某个目录下的所有文件和子文件夹，返回一个列表。

    列表里每一项都有：name（名字）、type（1=文件，2=文件夹）等信息。
    注意：这里出错会直接报错停止，绝不返回空列表——
    否则一次网络抖动会被误当成'文件全被删了'，把表格搞乱。
    """
    response = session.post(
        API_BASE + "/Repos/getSubDocListRS.do",
        data={"authCode": auth_code, "reposId": REPOS, "path": path},
        timeout=30,
    )
    response.raise_for_status()
    return response.json().get("data", [])


def upload_file(file_path):
    """把生成好的 Excel 表格上传回网盘。"""
    content = file_path.read_bytes()    # 读取文件的二进制内容
    response = session.post(
        API_BASE + "/Doc/uploadDocRS.do",
        data={"authCode": auth_code, "reposId": REPOS, "path": UPLOAD,
              "name": file_path.name, "size": len(content), "type": 1},
        files={"uploadFile": (file_path.name, content,
               "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        timeout=60,
    )
    response.raise_for_status()
    if response.json().get("status") != "ok":
        sys.exit("❌ 上传失败：" + str(response.json().get("msgInfo")))
    print("✅ 上传成功！")


# ============================================================
#  五、从文件名 / 文件夹名里提取信息的小函数
# ============================================================

def get_file_date(name):
    """从文件名里找出最早的一个合法日期（形如 20250113），转成 2025-01-13；找不到就返回 NA。"""
    if not name or name.lower().endswith(".txt"):   # txt 文件不看日期
        return "NA"
    dates = []
    for eight_digits in set(re.findall(r"\d{8}", name)):   # 找出所有 8 位数字
        try:
            d = datetime.strptime(eight_digits, "%Y%m%d")  # 试着当成日期解析
        except ValueError:
            continue                                        # 不是合法日期就跳过
        if 2000 <= d.year <= 2099:                          # 只保留 2000~2099 年的
            dates.append(d)
    return min(dates).strftime("%Y-%m-%d") if dates else "NA"   # 取最早的一个


def get_version(name):
    """从文件名里找出版本号，比如 V1、V2.1；找不到返回空字符串。"""
    found = re.search(r"V\d+(?:\.\d+)*", name)
    return found.group(0) if found else ""


def get_center(folder_name):
    """从文件夹名里解析出 (中心编号, 中心名称)。

    例如从 "xxx（TMF-site01-北京协和）" 里得到 ("site01", "北京协和")。
    """
    found = re.search(r"TMF-(.+?)）", folder_name, re.I)   # 先取出 TMF- 和 ）之间的部分
    site = found.group(1) if found else folder_name
    if not site:
        return "NA", "NA"
    found = re.search(r"site\d{2}", site, re.I)            # 找 site + 两位数字，作为中心编号
    center_id = found.group(0) if found else site
    rest = site.replace(center_id, "").strip("-")          # 去掉编号，剩下的当作名称
    chinese = re.search(r"[一-龥]+", rest)                  # 只取其中的中文部分
    center_name = chinese.group() if chinese else rest
    return center_id, center_name


def get_status(name):
    """根据文件名判断这个文件的状态。"""
    low = name.lower()
    if low.endswith(".txt"):                               # txt 是占位/说明文件
        return "占位符" if "文件传输入口" in low else "缺失文件"
    if low.endswith(".pdf") and not low.startswith(PREFIX):  # 不是本项目前缀的 pdf = 退回文件
        return "退回文件"
    return "已归档"                                         # 其余都算已归档


# ============================================================
#  六、把一个文件整理成表格里的一行；并递归遍历整个目录树
# ============================================================

def make_row(item, path, name, root_folder):
    """把网盘返回的一个文件信息，整理成 Excel 里的一行（顺序对应 HEADERS）。"""
    # 上传日期：优先用"最后修改时间"，没有就用"创建时间"（都是毫秒时间戳，要除以 1000）
    timestamp = item.get("latestEditTime") or item.get("createTime") or 0
    upload_date = datetime.fromtimestamp(timestamp / 1000).strftime("%Y-%m-%d") if timestamp else ""

    doc_id = str(item.get("docId", "")).strip()   # 文件在网盘里的唯一编号
    # 拼出这个文件的在线查看链接（path 和 name 要 Base64 编码）
    link = (API_BASE + "/web/project.html?vid=1&doc={d}&path={p}&name={n}&showType=1"
            ).format(d=doc_id, p=to_base64(path), n=to_base64(name)) if doc_id else ""

    parts = f"{path}/{name}".replace("//", "/").split("/")   # 把完整路径按 / 拆开
    chapter   = parts[-3] if len(parts) >= 3 else ""         # 倒数第 3 段 = 文件章节
    directory = parts[-2] if len(parts) >= 2 else ""         # 倒数第 2 段 = 文件目录

    status = get_status(name)
    center_id, center_name = get_center(root_folder)

    # 按 HEADERS 的顺序，返回一整行数据
    return [
        center_id, center_name, chapter, directory, name, link,
        get_version(name), get_file_date(name), upload_date,
        status, doc_id, ("TRUE" if status == "已归档" else ""),
    ]


def walk(path, root_folder, depth=10):
    """递归遍历一个目录：把里面所有文件整理成行；遇到子文件夹就再进去。

    depth 是"还能往下走几层"，防止目录太深或出错导致无限循环。
    """
    if depth <= 0:
        return []
    rows = []
    for item in list_folder(path):                 # 列出当前目录内容
        name = item["name"]
        if item["type"] == 1:                      # type=1 是文件
            rows.append(make_row(item, path, name, root_folder))
        elif item["type"] == 2:                    # type=2 是文件夹，进去继续遍历
            sub_path = f"{path}/{name}".replace("//", "/")
            rows += walk(sub_path, root_folder, depth - 1)
    return rows


# ============================================================
#  七、读取上一次生成的表格，用来对比出"新增/删除"
# ============================================================

def read_history():
    """找到本地最新的一份历史表格并读出来，返回 {文件编号: 整行数据} 的字典。"""
    files = glob.glob(str(SAVE_DIR / "*Tracker_*.xlsx"))   # 找所有历史表格
    if not files:
        return {}                                          # 一份都没有，返回空
    newest = max(files, key=os.path.getmtime)              # 取修改时间最新的那一份
    wb = load_workbook(newest, data_only=True)
    ws = wb["TMF文件明细表"] if "TMF文件明细表" in wb.sheetnames else wb.active

    # 表头对不上就不比对，避免拿错数据
    if [cell.value for cell in ws[1]] != HEADERS:
        print("⚠️ 历史表头不一致，跳过对比")
        return {}

    history = {}
    for row in ws.iter_rows(min_row=2, values_only=True):  # 从第 2 行开始逐行读
        doc_id = str(row[COL_DOCID]).strip()
        if doc_id and str(row[COL_STATUS]).strip() != "已删除":
            history[doc_id] = list(row)
    return history


# ============================================================
#  八、把数据写进 Excel 的一个工作表（Sheet）
# ============================================================

LINK_FONT = Font(color="0000FF", underline="single")   # 蓝色 + 下划线，用来显示超链接


def write_sheet(ws, title, rows):
    """把若干行数据写进一个工作表 ws，并给'文件名称'加上可点击的超链接。"""
    ws.title = title
    ws.append(HEADERS)                 # 第一行写表头
    for row in rows:
        ws.append(row)                 # 逐行写入数据
        # 如果这行有链接、且不是"已删除"，就把"文件名称"单元格变成可点击链接
        if row[COL_URL] and row[COL_STATUS] != "已删除":
            cell = ws.cell(row=ws.max_row, column=COL_NAME + 1)  # openpyxl 列号从 1 开始，所以 +1
            cell.hyperlink = row[COL_URL]
            cell.font = LINK_FONT


# ============================================================
#  九、主流程：把上面的步骤串起来
# ============================================================

def main():
    # 1) 输入密码并登录。密码优先从环境变量读（方便自动运行），否则运行时手动输入（更安全，不留痕）
    password = os.environ.get("TMF_PASSWORD") or getpass(f"请输入 {USERNAME} 的密码：")
    login(password)

    # 2) 抓取所有文件：先抓"主文件夹"，再抓"中心特定文件夹"下的每个子文件夹
    print("开始抓取网盘文件…")
    all_rows = walk(f"{FOLDER}/{TRIAL}", TRIAL)
    site_root = f"{FOLDER}/{SITE}"
    for sub in list_folder(site_root):
        if sub["type"] == 2:           # 只遍历文件夹
            all_rows += walk(f"{site_root}/{sub['name']}".replace("//", "/"), sub["name"])
    print(f"共抓取到 {len(all_rows)} 个文件")

    # 3) 和历史表格对比，算出"新增"和"删除"
    #    用"文件编号"当作每个文件的唯一身份
    current = {row[COL_DOCID]: row for row in all_rows if row[COL_DOCID]}
    history = read_history()
    added = [current[i] for i in current.keys() - history.keys()]   # 现在有、历史没有 = 新增
    deleted = []
    for i in history.keys() - current.keys():                       # 历史有、现在没有 = 删除
        row = list(history[i])
        row[COL_STATUS] = "已删除"      # 把状态改成"已删除"
        deleted.append(row)
    print(f"新增 {len(added)} 个，删除 {len(deleted)} 个，不变 {len(current.keys() & history.keys())} 个")

    # 4) 生成 Excel：第一个表是"全部文件"，第二个表是"本次变更"
    SAVE_DIR.mkdir(parents=True, exist_ok=True)   # 保存文件夹不存在就自动创建
    file_name = f"{Path(FOLDER).name}-Tracker_{datetime.now():%Y%m%d%H%M}.xlsx"
    file_path = SAVE_DIR / file_name
    wb = Workbook()
    write_sheet(wb.active, "TMF文件明细表", all_rows)      # 第一个工作表
    write_sheet(wb.create_sheet(), "TMF变更追踪", added + deleted)  # 第二个工作表
    wb.save(file_path)
    print(f"已保存到本地：{file_path}")

    # 5) 上传回网盘
    upload_file(file_path)
    print("🎉 全部完成！")


# 只有直接运行本文件时才执行 main()（被别的文件导入时不会自动跑）
if __name__ == "__main__":
    main()
