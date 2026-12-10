import json
import requests
import time
from bs4 import BeautifulSoup

DEPT_IDS = {
    "Civil Engineering": 2,
    "Computer Science & Engg.": 15,
    "Electrical Engineering": 16,
    "Electronics & Communication Engineering": 17,
    "Information Technology": 21,
    "Mechanical Engineering": 30,
    "Production Engineering": 31,
    "Applied Science": 1,
    "Business Administration": 28,
    "Computer Applications": 29,
    "Computer Center": 2,
    "School of Architecture": 99,
    "Sports": 22,
    "Workshops": 23,
}

headers = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
}

all_qa_pairs = []

for dept_name, dept_id in DEPT_IDS.items():
    url = "https://gndec.ac.in/faculty/?deptt=" + str(dept_id)
    print("Scraping {} (dept_id={})...".format(dept_name, dept_id))

    try:
        resp = requests.get(url, headers=headers, timeout=15)
        if resp.status_code != 200:
            print("  HTTP {} - SKIPPED".format(resp.status_code))
            continue

        soup = BeautifulSoup(resp.text, "html.parser")
        rows = soup.find_all("tr")

        for row in rows:
            cells = row.find_all(["td", "th"])
            if len(cells) < 3:
                continue

            name = cells[0].get_text(strip=True) if cells[0] else ""
            if not name or len(name) < 3 or len(name) > 50:
                continue
            if any(kw in name.lower() for kw in ["name", "name of faculty", "faculty name", "name of faculty member"]):
                continue

            desig = cells[1].get_text(strip=True) if len(cells) > 1 else ""

            email = ""
            for cell in cells:
                text = cell.get_text(strip=True)
                if "@" in text:
                    email = text
                    break

            subjects = ""
            for cell in cells:
                text = cell.get_text(strip=True)
                if len(text) < 3 or len(text) > 100:
                    continue
                if "@" in text:
                    continue
                skip_words = ["department", "department head", "head of department", "principal", "director", "professor", "professor", "assistant", "associate", "lecturer", "instructor", "lab", "lab supdt", "dpe", "phone", "phone no", "mobile", "mobile no", "email", "email id", "email id:"]
                if any(kw in text.lower() for kw in skip_words):
                    continue
                subjects += text + "; "

            if not subjects:
                continue

            desig_clean = desig.strip()
            if not desig_clean:
                desig_clean = "Professor"

            ans = "{} ({}) teaches {} in {} department at GNDEC.".format(name, desig_clean, subjects.strip(), dept_name)
            if email:
                ans += " Email: {}".format(email)

            all_qa_pairs.append({
                "question": "Who teaches {} in {}?".format(subjects.strip(), dept_name),
                "answer": ans,
                "section": "Faculty - Teaching Subjects",
                "source_file": "gndec.ac.in",
                "doc_url": url
            })

        print("  Found {} total Q&A pairs so far".format(len(all_qa_pairs)))

    except Exception as e:
        print("  Error: {}".format(e))

    time.sleep(1)

print()
print("Total faculty-subject Q&A pairs: {}".format(len(all_qa_pairs)))

import os
os.makedirs("/Users/sharnmac/Developer/gndec_rag/backend/data", exist_ok=True)
with open("/Users/sharnmac/Developer/gndec_rag/backend/data/faculty_subjects.json", "w") as f:
    json.dump(all_qa_pairs, f, indent=2, ensure_ascii=False)
print("Saved {} pairs to backend/data/faculty_subjects.json".format(len(all_qa_pairs)))
