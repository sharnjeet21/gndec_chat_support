import json
import requests
from bs4 import BeautifulSoup
import re
import time

# Department timetable URLs (from the subdomain discovery)
DEPT_TIMETABLES = {
    "Civil Engineering": "https://ce.gndec.ac.in/?q=node/5",
    "Computer Science & Engg.": "https://cse.gndec.ac.in/?q=node/5",
    "Electrical Engineering": "https://ee.gndec.ac.in/?q=node/5",
    "Electronics & Communication Engineering": "https://ece.gndec.ac.in/?q=node/5",
    "Information Technology": "https://it.gndec.ac.in/?q=node/5",
    "Mechanical Engineering": "https://me.gndec.ac.in/?q=node/5",
    "Production Engineering": "https://me.gndec.ac.in/?q=node/5",  # Same as Mech
    "Applied Science": "https://appsc.gndec.ac.in/time_tables",
    "Business Administration": "https://mba.gndec.ac.in/?q=node/5",
    "Computer Applications": "https://mca.gndec.ac.in/?q=node/5",
    "School of Architecture": "https://architecture.gndec.ac.in/website1/node/5",  # Contact page, check for timetable
}

headers = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
}

all_faculty_subjects = []

def extract_from_table(soup, dept_name, source_url):
    """Extract faculty-subject from timetable tables"""
    pairs = []
    tables = soup.find_all("table")
    
    for table in tables:
        rows = table.find_all("tr")
        if not rows:
            continue
        
        # Try to find header row to identify columns
        headers_found = []
        for row in rows[:3]:  # Check first 3 rows for headers
            cells = row.find_all(["th", "td"])
            cell_texts = [c.get_text(strip=True).lower() for c in cells]
            if any(kw in " ".join(cell_texts) for kw in ["subject", "faculty", "teacher", "instructor", "room", "period", "time", "section", "semester", "branch", "course"]):
                headers_found = cell_texts
                break
        
        # Now parse data rows
        for row in rows:
            cells = row.find_all(["td", "th"])
            if len(cells) < 2:
                continue
            
            cell_texts = [c.get_text(strip=True) for c in cells]
            
            # Skip header rows
            if any(kw in " ".join(cell_texts).lower() for kw in ["subject", "faculty", "teacher", "instructor", "period", "time", "room", "semester", "branch", "section", "code", "course"]):
                if len(cell_texts) > 3 and all(len(t) < 20 for t in cell_texts[:3]):  # Likely header
                    continue
            
            # Look for faculty names (patterns like Dr., Prof., Mr., Ms., or known faculty names)
            for i, text in enumerate(cell_texts):
                if not text or len(text) < 3:
                    continue
                
                # Check if this looks like a faculty name
                is_faculty = False
                faculty_name = ""
                subject = ""
                
                # Pattern: Dr. X Y, Prof. X Y, Mr. X Y, Ms. X Y, or just Name
                if re.match(r"^(Dr\.|Prof\.|Mr\.|Ms\.|Mrs\.)\s+[A-Z]", text):
                    is_faculty = True
                    faculty_name = text
                    # Subject might be in adjacent cell
                    if i > 0:
                        subject = cell_texts[i-1]
                    elif i < len(cell_texts) - 1:
                        subject = cell_texts[i+1]
                elif re.match(r"^[A-Z][a-z]+\s+[A-Z][a-z]+\s+[A-Z][a-z]+$", text):  # Three names
                    # Could be faculty
                    is_faculty = True
                    faculty_name = text
                    if i > 0:
                        subject = cell_texts[i-1]
                    elif i < len(cell_texts) - 1:
                        subject = cell_texts[i+1]
                elif re.match(r"^[A-Z][a-z]+\s+[A-Z][a-z]+$", text):  # Two names
                    # Could be faculty or subject
                    if any(kw in text.lower() for kw in ["singh", "sharma", "gill", "kaur", "verma", "gupta", "agarwal", "jain", "mittal", "bansal", "garg", "goel", "jindal", "narang", "chawla", "malhotra", "arora", "batra", "dhawan", "kapoor", "mehra", "narula", "sachdeva", "sethi", "tandon", "wadhwa"]):
                        is_faculty = True
                        faculty_name = text
                        if i > 0:
                            subject = cell_texts[i-1]
                        elif i < len(cell_texts) - 1:
                            subject = cell_texts[i+1]
                
                # Also check for subject codes like CS-301, MA-101, etc.
                for j, t in enumerate(cell_texts):
                    if re.match(r"^[A-Z]{2,4}[-\s]?\d{3}", t):
                        subject = t
                
                if is_faculty and subject and len(subject) > 2:
                    # Clean subject
                    subject = re.sub(r"^(subject|course|paper|code)[\s:]*", "", subject, flags=re.I).strip()
                    if len(subject) > 2:
                        pairs.append({
                            "faculty": faculty_name,
                            "subject": subject,
                            "department": dept_name,
                            "source_url": source_url
                        })
    
    return pairs

def extract_from_text(soup, dept_name, source_url):
    """Extract from plain text if tables don't work"""
    pairs = []
    text = soup.get_text()
    
    # Look for patterns like "Subject: Faculty" or "Faculty - Subject"
    patterns = [
        r"([A-Z]{2,4}[-\s]?\d{3}[A-Z]?)\s*[:-]\s*([A-Z][a-z]+\s+[A-Z][a-z]+)",
        r"(Dr\.|Prof\.|Mr\.|Ms\.)\s+([A-Z][a-z]+\s+[A-Z][a-z]+)\s*[:-]\s*([A-Z]{2,4}[-\s]?\d{3})",
        r"([A-Z][a-z]+\s+[A-Z][a-z]+)\s*[:-]\s*([A-Z]{2,4}[-\s]?\d{3})",
    ]
    
    for pattern in patterns:
        matches = re.findall(pattern, text)
        for match in matches:
            if len(match) >= 2:
                if re.match(r"[A-Z]{2,4}[-\s]?\d{3}", match[0]):
                    subject, faculty = match[0], match[1]
                else:
                    faculty, subject = match[0], match[1]
                
                if "Dr." in faculty or "Prof." in faculty or "Mr." in faculty or "Ms." in faculty:
                    pass
                else:
                    faculty = "Prof. " + faculty
                
                pairs.append({
                    "faculty": faculty.strip(),
                    "subject": subject.strip(),
                    "department": dept_name,
                    "source_url": source_url
                })
    
    return pairs

for dept_name, url in DEPT_TIMETABLES.items():
    print(f"Scraping {dept_name} timetable: {url}")
    
    try:
        resp = requests.get(url, headers=headers, timeout=20)
        if resp.status_code != 200:
            print(f"  HTTP {resp.status_code} - SKIPPED")
            continue
        
        soup = BeautifulSoup(resp.text, "html.parser")
        
        # Try table extraction
        pairs = extract_from_table(soup, dept_name, url)
        
        # Try text extraction
        text_pairs = extract_from_text(soup, dept_name, url)
        pairs.extend(text_pairs)
        
        # Deduplicate
        seen = set()
        unique_pairs = []
        for p in pairs:
            key = (p["faculty"], p["subject"])
            if key not in seen:
                seen.add(key)
                unique_pairs.append(p)
        
        all_faculty_subjects.extend(unique_pairs)
        print(f"  Found {len(unique_pairs)} faculty-subject pairs")
        
    except Exception as e:
        print(f"  Error: {e}")
    
    time.sleep(1)

# Save
with open("/Users/sharnmac/Developer/gndec_rag/backend/data/timetable_faculty_subjects.json", "w") as f:
    json.dump(all_faculty_subjects, f, indent=2, ensure_ascii=False)

print("\nTotal faculty-subject pairs from timetables: {}".format(len(all_faculty_subjects)))
for p in all_faculty_subjects[:20]:
    print(f"  {p['faculty']} -> {p['subject']} ({p['department']})")
