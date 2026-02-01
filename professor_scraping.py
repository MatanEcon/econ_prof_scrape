"""
Enhanced Economics Professors Scraper for Israeli Universities

IMPROVEMENTS:
- Better URL discovery and validation
- Enhanced research interests extraction with multiple strategies
- Improved education parsing (PhD/Postdoc)
- Better personal website detection
- Email extraction
- Academic title detection
- Retry logic and error handling
- Progress tracking
- Data validation and cleaning

USAGE:
    pip install requests beautifulsoup4 lxml
    python econ_professors_scraper.py
"""

import requests
from bs4 import BeautifulSoup
import re
import csv
import time
from urllib.parse import urljoin, urlparse, parse_qs
import concurrent.futures
from collections import defaultdict
import logging

# Setup logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

# --------------------------- CONFIG ---------------------------------
DEPT_PAGES = {
    "Tel Aviv University": [
        "https://en-econ.tau.ac.il/staff/academic",
        "https://econ.tau.ac.il/staff/academic",
    ],
    "Hebrew University": [
        "https://en.economics.huji.ac.il/people/faculty-classification/academic-faculty",
        "https://economics.huji.ac.il/%D7%90%D7%A0%D7%A9%D7%99%D7%9D?411=2505",
    ],
    "Ben-Gurion University": [
        "https://in.bgu.ac.il/humsos/econ/Pages/StaffMembers.aspx?view=%D7%A1%D7%92%D7%9C%20%D7%90%D7%A7%D7%93%D7%9E%D7%99",
        "https://in.bgu.ac.il/en/humsos/Econ/Pages/StaffMembers.aspx?view=%D7%A1%D7%92%D7%9C%20%D7%90%D7%A7%D7%93%D7%9E%D7%99",
    ],
    "University of Haifa": [
        "https://econ.hevra.haifa.ac.il/index.php/en/people/faculty",
        "https://econ.hevra.haifa.ac.il/index.php/faculty-staff-he/academic-staff",
    ],
    "Ariel University": [
        "https://www.ariel.ac.il/wp/economics/en/faculty/",
        "https://www.ariel.ac.il/wp/economics/%d7%a1%d7%92%d7%9c-%d7%94%d7%9e%d7%97%d7%9c%d7%a7%d7%94/",
    ],
    "Bar-Ilan University": [
        "https://econ.biu.ac.il/en/faculty",
        "https://econ.biu.ac.il/faculty",
    ],
    "Reichman University": [
        "https://www.runi.ac.il/en/schools/economics/faculty/#tab2",
        "https://www.runi.ac.il/en/",
    ]
}

OUTPUT_CSV = "econ_professors_israel.csv"
RATE_LIMIT = 1.2
MAX_WORKERS = 4
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"

# --------------------------- SESSION SETUP ---------------------------------
session = requests.Session()
session.headers.update({
    "User-Agent": USER_AGENT,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.5",
})

# --------------------------- UTILITIES ---------------------------------

def safe_get(url, max_tries=3):
    """GET with retry and exponential backoff."""
    for attempt in range(max_tries):
        try:
            r = session.get(url, timeout=20, allow_redirects=True)
            time.sleep(RATE_LIMIT)
            if r.status_code == 200:
                return r.text
            elif r.status_code == 404:
                logger.warning(f"404 for {url}")
                return None
            else:
                logger.warning(f"Status {r.status_code} for {url}")
        except requests.RequestException as e:
            logger.warning(f"Attempt {attempt + 1} failed for {url}: {e}")
            time.sleep(2 ** attempt)
    return None


def make_soup(html):
    return BeautifulSoup(html, "lxml")


def normalize_text(t):
    if not t:
        return ""
    return " ".join(t.split()).strip()


def extract_email(soup_or_text):
    """Extract email address from soup or text."""
    if isinstance(soup_or_text, BeautifulSoup):
        text = soup_or_text.get_text()
    else:
        text = str(soup_or_text)
    
    emails = re.findall(r'\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Z|a-z]{2,}\b', text)
    return emails[0] if emails else None


def extract_title(soup):
    """Extract academic title (Prof., Dr., etc.)."""
    text = soup.get_text()[:500]  # Check first 500 chars
    titles = ['Professor', 'Prof.', 'Dr.', 'Senior Lecturer', 'Lecturer', 
              'Assistant Professor', 'Associate Professor', 'Emeritus']
    for title in titles:
        if re.search(rf'\b{re.escape(title)}\b', text, re.IGNORECASE):
            return title
    return None


def is_profile_link(href, base_domain, anchor_text=""):
    """Enhanced heuristic for identifying profile pages."""
    if not href:
        return False
    
    href_lower = href.lower()
    text_lower = anchor_text.lower()
    
    # Skip non-profile files
    if any(ext in href_lower for ext in ['.pdf', '.doc', '.zip', '.jpg', '.png', '.ppt']):
        return False
    
    # Skip common non-profile pages
    skip_terms = ['news', 'event', 'contact', 'about', 'publication', 'course', 'download']
    if any(term in href_lower for term in skip_terms):
        return False
    
    # Strong indicators in URL
    if any(k in href_lower for k in ['profile', '/people/', '/faculty/', '/staff/', '/person/', '/academic']):
        return True
    
    # Check for name patterns in URL (e.g., /~name, /smith-john)
    if re.search(r'/~[a-z]+|/[a-z]+-[a-z]+/?$', href_lower):
        return True
    
    # If anchor text looks like a name (2-3 capitalized words)
    words = anchor_text.split()
    if 2 <= len(words) <= 4 and all(w[0].isupper() for w in words if w):
        return True
    
    return False


# --------------------------- EXTRACTION FUNCTIONS ---------------------------------

def extract_profiles_from_directory(html, base_url):
    """Extract profile links from directory page."""
    soup = make_soup(html)
    found = []
    base_domain = urlparse(base_url).netloc
    
    # Look for faculty lists in common structures
    containers = soup.find_all(['div', 'section', 'article', 'ul', 'table'])
    
    for container in containers:
        anchors = container.find_all('a', href=True)
        for a in anchors:
            href = a.get('href')
            text = normalize_text(a.get_text())
            
            if not href or not text:
                continue
            
            full_url = urljoin(base_url, href)
            
            if is_profile_link(full_url, base_domain, text):
                found.append((text, full_url))
    
    # Deduplicate
    unique = {}
    for name, url in found:
        if url not in unique and len(name) > 3:
            unique[url] = name
    
    return [(name, url) for url, name in unique.items()]


def extract_research_interests(soup, text):
    """Enhanced research interests extraction."""
    
    # Strategy 1: Look for labeled sections
    patterns = [
        (r'Research\s+(?:interests?|areas?|fields?)[:\s]+(.+?)(?=\n\n|\n[A-Z]|$)', re.IGNORECASE | re.DOTALL),
        (r'Areas?\s+of\s+(?:research|interest)[:\s]+(.+?)(?=\n\n|\n[A-Z]|$)', re.IGNORECASE | re.DOTALL),
        (r'Interests?[:\s]+(.+?)(?=\n\n|\n[A-Z]|$)', re.IGNORECASE | re.DOTALL),
        (r'תחומי\s+מחקר[:\s]+(.+?)(?=\n|$)', re.DOTALL),
    ]
    
    for pattern, flags in patterns:
        m = re.search(pattern, text, flags)
        if m:
            candidate = normalize_text(m.group(1))
            if 10 < len(candidate) < 800:
                return candidate
    
    # Strategy 2: Look for specific HTML elements
    for tag in soup.find_all(['div', 'section', 'p']):
        tag_text = tag.get_text().lower()
        if any(k in tag_text for k in ['research interest', 'research area', 'research field']):
            full_text = normalize_text(tag.get_text())
            if 20 < len(full_text) < 800:
                # Clean up the label
                cleaned = re.sub(r'^.*?(?:interests?|areas?|fields?)[:\s]+', '', full_text, flags=re.IGNORECASE)
                return normalize_text(cleaned)
    
    return None


def extract_education(text):
    """Extract PhD and Postdoc information."""
    phd_info = None
    postdoc_info = None
    
    # PhD patterns
    phd_patterns = [
        r'(Ph\.?D\.?.*?(?:University|Institute|College)[^.]*\.)',
        r'(Doctor(?:ate|al).*?(?:University|Institute)[^.]*\.)',
        r'(Ph\.?D\.?[,\s]+[A-Z][^.]{10,80})',
    ]
    
    for pat in phd_patterns:
        m = re.search(pat, text, re.IGNORECASE)
        if m:
            phd_info = normalize_text(m.group(1))[:200]
            break
    
    # Postdoc patterns
    postdoc_patterns = [
        r'(Post[-\s]?doc(?:toral)?.*?(?:University|Institute|College)[^.]*\.)',
        r'(Post[-\s]?doc(?:toral)?[,\s]+[A-Z][^.]{10,80})',
    ]
    
    for pat in postdoc_patterns:
        m = re.search(pat, text, re.IGNORECASE)
        if m:
            postdoc_info = normalize_text(m.group(1))[:200]
            break
    
    return phd_info, postdoc_info


def find_personal_website(soup, page_url):
    """Find personal website link."""
    anchors = soup.find_all('a', href=True)
    
    # Strategy 1: Look for labeled links
    for a in anchors:
        text = a.get_text().lower()
        if any(k in text for k in ['personal', 'homepage', 'website', 'my site', 'my page']):
            return urljoin(page_url, a['href'])
    
    # Strategy 2: Look for external academic links
    base_domain = urlparse(page_url).netloc
    for a in anchors:
        href = a['href']
        if href.startswith('http'):
            domain = urlparse(href).netloc
            if domain != base_domain and any(k in domain for k in ['edu', 'ac.', 'researchgate', 'scholar.google']):
                return href
    
    return None


def parse_profile_page(html, page_url):
    """Main profile parsing function."""
    soup = make_soup(html)
    text = soup.get_text(separator=' ', strip=True)
    
    data = {
        'name': None,
        'title': None,
        'email': None,
        'research_interests': None,
        'personal_website': None,
        'phd': None,
        'postdoc': None
    }
    
    # Extract name
    for tag_name in ['h1', 'h2']:
        tag = soup.find(tag_name)
        if tag:
            name_text = normalize_text(tag.get_text())
            if 3 < len(name_text) < 80 and not any(k in name_text.lower() for k in ['department', 'university', 'faculty']):
                data['name'] = name_text
                break
    
    # Extract other fields
    data['title'] = extract_title(soup)
    data['email'] = extract_email(soup)
    data['research_interests'] = extract_research_interests(soup, text)
    data['personal_website'] = find_personal_website(soup, page_url)
    data['phd'], data['postdoc'] = extract_education(text)
    
    return data


def check_phd_israel(phd_text):
    """Check if PhD was obtained in Israel."""
    if not phd_text:
        return None
    
    israel_indicators = [
        'tel aviv', 'hebrew university', 'ben gurion', 'ben-gurion',
        'university of haifa', 'bar ilan', 'bar-ilan', 'reichman',
        'ariel university', 'technion', 'weizmann', 'israel', '.il'
    ]
    
    lower = phd_text.lower()
    return any(ind in lower for ind in israel_indicators)


# --------------------------- MAIN PROCESSING ---------------------------------

def process_department(dept_name, urls):
    """Process all URLs for a department."""
    logger.info(f"Processing {dept_name}...")
    results = []
    seen_names = set()
    
    for url in urls:
        logger.info(f"  Fetching directory: {url}")
        html = safe_get(url)
        if not html:
            continue
        
        try:
            profiles = extract_profiles_from_directory(html, url)
            logger.info(f"  Found {len(profiles)} potential profiles")
        except Exception as e:
            logger.error(f"  Error extracting profiles: {e}")
            continue
        
        for name, profile_url in profiles:
            # Skip duplicates
            name_key = name.lower()
            if name_key in seen_names:
                continue
            seen_names.add(name_key)
            
            logger.info(f"    Fetching profile: {name}")
            prof_html = safe_get(profile_url)
            
            if not prof_html:
                results.append({
                    'university': dept_name,
                    'name': name,
                    'title': None,
                    'email': None,
                    'profile_url': profile_url,
                    'research_interests': None,
                    'personal_website': None,
                    'phd': None,
                    'postdoc': None,
                    'phd_in_israel': None
                })
                continue
            
            pdata = parse_profile_page(prof_html, profile_url)
            
            # If missing info, try personal website
            if pdata.get('personal_website') and not pdata.get('research_interests'):
                logger.info(f"      Checking personal website for {name}")
                pw_html = safe_get(pdata['personal_website'])
                if pw_html:
                    extra = parse_profile_page(pw_html, pdata['personal_website'])
                    if extra.get('research_interests'):
                        pdata['research_interests'] = extra['research_interests']
                    if not pdata.get('phd') and extra.get('phd'):
                        pdata['phd'] = extra['phd']
                    if not pdata.get('postdoc') and extra.get('postdoc'):
                        pdata['postdoc'] = extra['postdoc']
            
            results.append({
                'university': dept_name,
                'name': pdata.get('name') or name,
                'title': pdata.get('title'),
                'email': pdata.get('email'),
                'profile_url': profile_url,
                'research_interests': pdata.get('research_interests'),
                'personal_website': pdata.get('personal_website'),
                'phd': pdata.get('phd'),
                'postdoc': pdata.get('postdoc'),
                'phd_in_israel': check_phd_israel(pdata.get('phd'))
            })
    
    logger.info(f"Completed {dept_name}: {len(results)} professors")
    return results


def main():
    """Main execution."""
    logger.info("Starting scraper...")
    all_results = []
    
    with concurrent.futures.ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
        futures = {executor.submit(process_department, uni, urls): uni 
                   for uni, urls in DEPT_PAGES.items()}
        
        for future in concurrent.futures.as_completed(futures):
            uni = futures[future]
            try:
                results = future.result()
                all_results.extend(results)
            except Exception as e:
                logger.error(f"Error processing {uni}: {e}")
    
    # Write CSV
    fieldnames = [
        'university', 'name', 'title', 'email', 'profile_url', 
        'personal_website', 'research_interests', 'phd', 'postdoc', 'phd_in_israel'
    ]
    
    with open(OUTPUT_CSV, 'w', newline='', encoding='utf-8') as fout:
        writer = csv.DictWriter(fout, fieldnames=fieldnames)
        writer.writeheader()
        for row in all_results:
            writer.writerow({k: (row.get(k) or '') for k in fieldnames})
    
    logger.info(f"\n{'='*60}")
    logger.info(f"COMPLETED: Wrote {len(all_results)} professors to {OUTPUT_CSV}")
    logger.info(f"{'='*60}")
    
    # Summary statistics
    by_uni = defaultdict(int)
    with_research = sum(1 for r in all_results if r.get('research_interests'))
    with_email = sum(1 for r in all_results if r.get('email'))
    
    for row in all_results:
        by_uni[row['university']] += 1
    
    logger.info("\nSummary:")
    for uni, count in sorted(by_uni.items()):
        logger.info(f"  {uni}: {count} professors")
    logger.info(f"\nProfiles with research interests: {with_research}/{len(all_results)}")
    logger.info(f"Profiles with email: {with_email}/{len(all_results)}")


if __name__ == '__main__':
    main()
