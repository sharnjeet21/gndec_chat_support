import requests
from bs4 import BeautifulSoup
import re
import json
import time

headers = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36'}

# Department timetable index pages
DEPT_TIMETABLE_PAGES = {
    "Civil Engineering": "https://ce.gndec.ac.in/?q=node/5",
    "Computer Science & Engg.": "https://cse.gndec.ac.in/?q=node/5",
    "Electrical Engineering": "https://ee.gndec.ac.in/?q=node/5",
    "Electronics & Communication Engineering": "https://ece.gndec.ac.in/?q=node/5",
    "Information Technology": "https://it.gndec.ac.in/?q=node/5",
    "Mechanical Engineering": "https://me.gndec.ac.in/?q=node/5",
    "Production Engineering": "https://me.gndec.ac.in/?q=node/5",
    "Applied Science": "https://appsc.gndec.ac.in/time_tables",
    "Business Administration": "https://mba.gndec.ac.in/?q=node/5",
    "Computer Applications": "https://mca.gndec.ac.in/?q=node/5",
}

# Faculty pages for code-to-name mapping
FACULTY_DEPT_IDS = {
    "Applied Science": 1,
    "Civil Engineering": 14,
    "Computer Science & Engg.": 15,
    "Electrical Engineering": 16,
    "Electronics & Communication Engineering": 17,
    "Information Technology": 21,
    "Business Administration": 28,
    "Computer Applications": 29,
    "Mechanical Engineering": 30,
    "Production Engineering": 31,
    "School of Architecture": 99,
}

def get_faculty_code_map(dept_name, dept_id):
    """Fetch faculty from gndec.ac.in/faculty and generate FET code mappings"""
    url = f"https://gndec.ac.in/faculty/?deptt={dept_id}"
    try:
        resp = requests.get(url, headers=headers, timeout=15)
        if resp.status_code != 200:
            return {}
        
        soup = BeautifulSoup(resp.text, 'html.parser')
        code_to_faculty = {}
        
        for row in soup.find_all('tr'):
            cells = row.find_all(['td', 'th'])
            if len(cells) < 2:
                continue
            name = cells[0].get_text(strip=True)
            desig = cells[1].get_text(strip=True) if len(cells) > 1 else ''
            email = ''
            for c in cells:
                t = c.get_text(strip=True)
                if '@' in t:
                    email = t
                    break
            
            if not name or len(name) < 3 or name.lower() in ['name', 'name of faculty', 'faculty name']:
                continue
            
            # Generate all possible FET codes for this name
            clean = name.replace('Dr.', '').replace('Prof.', '').replace('Mr.', '').replace('Ms.', '').replace(',', '').strip()
            words = clean.split()
            codes = set()
            
            if len(words) >= 1:
                # First 3 of last name
                codes.add(words[-1][:3].upper())
                # First 4 of last name
                codes.add(words[-1][:4].upper())
            
            if len(words) >= 2:
                # Initials
                codes.add(''.join(w[0] for w in words).upper()[:4])
                # Last name first 3 + first initial
                codes.add(words[-1][:3].upper() + words[0][0].upper())
                # First name first 3 + last initial
                codes.add(words[0][:3].upper() + words[-1][0].upper())
            
            if len(words) >= 3:
                # First initial + rest initials
                codes.add(words[0][0].upper() + ''.join(w[0] for w in words[1:]).upper()[:3])
                # Three initials
                codes.add(''.join(w[0] for w in words[:3]).upper())
            
            for code in codes:
                if code:
                    if code not in code_to_faculty:
                        code_to_faculty[code] = []
                    code_to_faculty[code].append({
                        'name': name,
                        'designation': desig,
                        'email': email
                    })
        
        return code_to_faculty
    except Exception as e:
        print(f"  Error fetching faculty for {dept_name}: {e}")
        return {}

def extract_timetable_links(index_url):
    """Extract faculty timetable HTML links from department timetable page"""
    try:
        resp = requests.get(index_url, headers=headers, timeout=15)
        if resp.status_code != 200:
            return []
        
        soup = BeautifulSoup(resp.text, 'html.parser')
        links = []
        
        for a in soup.find_all('a', href=True):
            href = a['href']
            text = a.get_text(strip=True)
            # Look for "Faculty" timetable links
            if 'faculty' in text.lower() and ('teacher' in text.lower() or 'horizontal' in text.lower() or '.html' in href):
                if href.endswith('.html'):
                    # Make absolute URL
                    if href.startswith('http'):
                        full_url = href
                    elif href.startswith('/'):
                        full_url = 'https://gndec.ac.in' + href
                    else:
                        full_url = index_url.rsplit('/', 1)[0] + '/' + href
                    links.append({'url': full_url, 'text': text})
        
        return links
    except Exception as e:
        print(f"  Error extracting links from {index_url}: {e}")
        return []

def parse_faculty_timetable(url, code_to_faculty):
    """Parse a faculty timetable HTML file"""
    try:
        resp = requests.get(url, headers=headers, timeout=15)
        if resp.status_code != 200:
            return []
        
        soup = BeautifulSoup(resp.text, 'html.parser')
        
        # Build TOC mapping: code -> table ID
        toc_links = soup.select('ul li a[href^="#table_"]')
        toc_map = {}
        for a in toc_links:
            code = a.get_text(strip=True)
            anchor = a['href'].replace('#', '')
            toc_map[anchor] = code
        
        results = []
        
        # Find tables with matching IDs
        for table in soup.find_all('table', id=True):
            tid = table['id']
            if tid not in toc_map:
                continue
            
            faculty_code = toc_map[tid]
            
            # Skip non-faculty entries
            if any(x in faculty_code.lower() for x in ['self study', 'oe_other', 'm.tech_', 'x2', 'x3', 'x4', 'x', 'applied', 'math', 'me(faculty)']):
                continue
            
            # Look up faculty by code
            faculty_matches = code_to_faculty.get(faculty_code.upper(), [])
            if not faculty_matches:
                # Try partial match
                for code, matches in code_to_faculty.items():
                    if faculty_code.upper() in code or code in faculty_code.upper():
                        faculty_matches = matches
                        break
            
            # Extract subjects from this faculty's timetable
            subjects = set()
            for cell in table.find_all(['td', 'th']):
                text = cell.get_text(strip=True)
                if not text or text in ['---', '-x-', '', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday']:
                    continue
                if text.startswith('Timetable generated'):
                    continue
                if re.match(r'^\d+\.\d+ (AM|PM)', text):
                    continue
                # This is likely a subject entry
                # Format: "D4CE (STR)DCSLG-3" -> subject is "D4CE (STR)DCS"
                # Or: "M.TECH STR 1Adv Str AnalysisLG-3A" -> "M.TECH STR 1Adv Str Analysis"
                subjects.add(text[:100])
            
            for match in faculty_matches:
                for subject in subjects:
                    results.append({
                        'faculty': match['name'],
                        'designation': match['designation'],
                        'email': match['email'],
                        'subject': subject,
                        'faculty_code': faculty_code,
                        'department': '',
                        'source_url': url
                    })
        
        return results
    except Exception as e:
        print(f"  Error parsing {url}: {e}")
        return []

def main():
    all_pairs = []
    
    for dept_name, index_url in DEPT_TIMETABLE_PAGES.items():
        
        # Get faculty code mapping
        dept_id = FACULTY_DEPT_IDS.get(dept_name)
        if not dept_id:
            print(f"  No faculty dept ID for {dept_name}")
            continue
        
        code_to_faculty = get_faculty_code_map(dept_name, dept_id)
        print(f"  Faculty codes mapped: {len(code_to_faculty)} unique codes")
        
        # Get timetable links
        timetable_links = extract_timetable_links(index_url)
        print(f"  Faculty timetable links: {len(timetable_links)}")
        
        for link in timetable_links[:3]:  # Limit to first few for testing
            print(f"  Scraping: {link['text'][:50]}...")
            pairs = parse_faculty_timetable(link['url'], code_to_faculty)
            for p in pairs:
                p['department'] = dept_name
            all_pairs.extend(pairs)
            print(f"    Found {len(pairs)} faculty-subject pairs")
            time.sleep(0.5)
    
    # Save
    with open('timetable_faculty_subjects.json', 'w') as f:
        json.dump(all_pairs, f, indent=2, ensure_ascii=False)
    
    print("Total pairs: " + str(len(all_pairs)))
    for p in all_pairs[:20]:
        print(f"  {p['faculty']} -> {p['subject']} ({p['department']})")

if __name__ == '__main__':
    main()
