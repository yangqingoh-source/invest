import argparse
import json
import re
import time
from datetime import datetime
from pathlib import Path

import requests


HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    "Referer": "http://www.cninfo.com.cn/new/commonUrl/pageOfSearch?url=disclosure/list/search",
}


def safe_name(value: str) -> str:
    return re.sub(r'[<>:"/\\|?*\s]+', "", value)


def normalize_code(code: str) -> str:
    return str(code).strip().split(".")[0].zfill(6)


def market_suffix(code: str) -> str:
    if code.startswith("6"):
        return "SH"
    if code.startswith(("8", "4")):
        return "BJ"
    return "SZ"


def plate_column(code: str):
    if code.startswith(("6", "9")):
        return "sse", "sh"
    if code.startswith(("8", "4")):
        return "bj", "bj"
    return "szse", "sz"


def post_cninfo(url, data):
    for attempt in range(3):
        try:
            response = requests.post(url, headers=HEADERS, data=data, timeout=30)
            if response.status_code == 200:
                return response
        except requests.RequestException:
            pass
        time.sleep(1 + attempt)
    return None


def top_search(code):
    response = post_cninfo(
        "http://www.cninfo.com.cn/new/information/topSearch/query",
        {"keyWord": code, "maxNum": 10},
    )
    if not response:
        return None
    for item in response.json():
        if item.get("code") == code:
            return item
    return None


def query_announcements(company, year, start, end):
    code = company["code"]
    org_id = company.get("orgId")
    column, plate = plate_column(code)
    data = {
        "pageNum": 1,
        "pageSize": 30,
        "column": column,
        "tabName": "fulltext",
        "plate": plate,
        "stock": f"{code},{org_id}" if org_id else code,
        "secid": "",
        "category": "",
        "trade": "",
        "seDate": f"{start}~{end}",
        "sortName": "",
        "sortType": "",
        "isHLtitle": "true",
    }
    keys = [f"{year}年年度报告", f"{year}年度报告", f"{year}年年报"]
    announcements = []
    for key in keys:
        data["searchkey"] = key
        response = post_cninfo("http://www.cninfo.com.cn/new/hisAnnouncement/query", data)
        if response:
            announcements.extend(response.json().get("announcements") or [])
    return announcements


def clean_title(title):
    return re.sub(r"<.*?>", "", title or "")


def pick_report(announcements, year):
    exclude_words = ["摘要", "问询函", "回复", "专项说明", "取消", "提示性公告", "披露提示", "已取消"]
    seen = set()
    candidates = []
    for ann in announcements:
        title = clean_title(ann.get("announcementTitle"))
        ann_id = ann.get("announcementId") or ann.get("id") or title
        if ann_id in seen:
            continue
        seen.add(ann_id)
        if any(word in title for word in exclude_words):
            continue
        if "更正公告" in title:
            continue
        if str(year) in title and ("年度报告" in title or "年报" in title):
            candidates.append(ann)
    if not candidates:
        return None
    candidates.sort(
        key=lambda item: (
            1 if "更正" in clean_title(item.get("announcementTitle")) else 0,
            item.get("announcementTime") or 0,
        ),
        reverse=True,
    )
    return candidates[0]


def timestamp_to_date(ms):
    if not ms:
        return ""
    return datetime.fromtimestamp(ms / 1000).strftime("%Y-%m-%d")


def download_pdf(company, year, ann, output_dir, overwrite):
    folder = output_dir / f"{company['code']}_{safe_name(company['name'])}"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{company['code']}_{safe_name(company['name'])}_{year}_年度报告.pdf"
    url = "http://static.cninfo.com.cn/" + ann["adjunctUrl"]
    if overwrite or not path.exists() or path.stat().st_size == 0:
        response = requests.get(url, headers=HEADERS, timeout=60)
        response.raise_for_status()
        path.write_bytes(response.content)
    return path, url


def load_companies(args):
    companies = []
    if args.companies_json:
        data = json.loads(Path(args.companies_json).read_text(encoding="utf-8"))
        for item in data:
            companies.append({"name": item["name"], "code": normalize_code(item["code"])})
    for raw in args.company or []:
        if ":" not in raw:
            raise ValueError(f"--company must use name:code format, got {raw!r}")
        name, code = raw.split(":", 1)
        companies.append({"name": name.strip(), "code": normalize_code(code)})
    if not companies:
        raise ValueError("No companies provided. Use --company or --companies-json.")
    return companies


def default_date_range(year):
    return f"{year + 1}-01-01", f"{year + 1}-12-31"


def main():
    parser = argparse.ArgumentParser(description="Download official annual report PDFs from CNInfo.")
    parser.add_argument("--year", type=int, required=True)
    parser.add_argument("--company", action="append", help="Company in name:code format. Repeatable.")
    parser.add_argument("--companies-json", help="JSON list of objects with name and code.")
    parser.add_argument("--output-dir", default="downloads")
    parser.add_argument("--manifest")
    parser.add_argument("--start-date")
    parser.add_argument("--end-date")
    parser.add_argument("--overwrite", action="store_true")
    parser.add_argument("--sleep", type=float, default=1.0)
    args = parser.parse_args()

    start, end = args.start_date, args.end_date
    if not start or not end:
        default_start, default_end = default_date_range(args.year)
        start = start or default_start
        end = end or default_end

    output_dir = Path(args.output_dir).resolve()
    companies = load_companies(args)
    rows = []

    for company in companies:
        info = top_search(company["code"])
        if info:
            company["orgId"] = info.get("orgId")
            company["cninfoName"] = info.get("zwjc")

        status = "失败"
        remark = ""
        title = ""
        pub_date = ""
        source_url = ""
        local_path = ""
        try:
            anns = query_announcements(company, args.year, start, end)
            ann = pick_report(anns, args.year)
            if not ann:
                raise RuntimeError(f"未查询到匹配的{args.year}年报公告")
            title = clean_title(ann.get("announcementTitle"))
            pub_date = timestamp_to_date(ann.get("announcementTime"))
            path, source_url = download_pdf(company, args.year, ann, output_dir, args.overwrite)
            local_path = str(path)
            status = "成功"
        except Exception as exc:
            remark = str(exc)

        row = {
            "公司名称": company["name"],
            "股票代码": f"{company['code']}.{market_suffix(company['code'])}",
            "报告类型": "年度报告",
            "报告期间": f"{args.year}年度",
            "公告标题": title,
            "公告日期": pub_date,
            "来源网站": "巨潮资讯网",
            "来源链接": source_url,
            "本地文件路径": local_path,
            "下载状态": status,
            "备注": remark,
        }
        rows.append(row)
        print(f"{company['code']} {company['name']} {status} {title or remark}")
        time.sleep(args.sleep)

    manifest = {
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "task": f"{args.year}年报PDF下载",
        "reports": rows,
    }
    manifest_path = Path(args.manifest) if args.manifest else Path(f"annual_{args.year}_pdf_manifest_{datetime.now().strftime('%Y%m%d')}.json")
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(manifest, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
