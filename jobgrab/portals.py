"""Portal adapters. Each portal is data, not code: search URL, card selectors, apply buttons.

Portals change their markup often. Every selector is a list of fallbacks; the scout also has a
generic link harvester (job-URL regex) so a markup change degrades to "fewer fields", not "zero jobs".
When a portal breaks, fix it here — nothing else needs to change.
"""
from urllib.parse import quote_plus

PORTALS = {
    "naukri": {
        "name": "Naukri", "login": "https://www.naukri.com/nlogin/login",
        # no ctcFilter: most Naukri posts hide pay and the filter silently drops them; pay is judged later
        "search": "https://www.naukri.com/{q}-jobs-in-{loc}?experience=12&jobAge=7",
        "queries": ["lead devops engineer", "devops lead", "devops manager", "principal devops engineer",
                    "devops architect", "sre lead", "platform engineering lead", "release engineering manager"],
        "slug": "dash",
        "card": [".srp-jobtuple-wrapper", "article.jobTuple", "div.cust-job-tuple"],
        "title": ["a.title", ".title"], "company": ["a.comp-name", ".comp-name", ".subTitle"],
        "location": [".locWdth", ".loc-wrap", ".location"], "salary": [".sal-wrap", ".salary"],
        "exp": [".expwdth", ".exp-wrap", ".experience"],
        "link_re": r"naukri\.com/job-listings-",
        "desc": [".styles_JDC__dang-inner-html__h0K4t", ".job-desc", "section.job-desc"],
        "apply": ["#apply-button", "button:has-text('Apply')", "button:has-text('I am interested')"],
        "external_markers": ["Apply on company site"],
        "cities": {"Hyderabad": "hyderabad", "Bengaluru": "bengaluru", "Chennai": "chennai", "Pune": "pune"},
    },
    "linkedin": {
        "name": "LinkedIn", "login": "https://www.linkedin.com/login",
        # f_E 4,5,6 = Mid-Senior, Director, Executive (most Lead roles are tagged Mid-Senior); last 7 days
        "search": "https://www.linkedin.com/jobs/search/?keywords={q}&location={loc}&f_TPR=r604800&f_E=4%2C5%2C6",
        # LinkedIn understands OR/AND: 4 broad searches per city instead of 18 narrow ones (fewer page loads = less throttling)
        "queries": ['(devops OR "site reliability" OR SRE) AND (lead OR principal OR staff OR head OR manager OR architect)',
                    '"platform engineering" AND (lead OR principal OR manager OR head)',
                    '("release engineering" OR "build and release" OR "CI/CD") AND (lead OR manager OR principal)',
                    '"forward deployed engineer" OR "AI platform engineer"'],
        "results_pane": [".jobs-search-results-list", ".scaffold-layout__list > div", ".scaffold-layout__list"],
        "slug": "plus",
        "card": ["li.scaffold-layout__list-item", "li[data-occludable-job-id]", "div.job-card-container",
                 "li.jobs-search-results__list-item"],
        "title": ["a.job-card-container__link strong", "a.job-card-list__title--link strong", "a.job-card-list__title",
                  ".job-card-list__title--link", "a.job-card-container__link", "strong"],
        "company": [".artdeco-entity-lockup__subtitle", ".job-card-container__primary-description"],
        "location": [".job-card-container__metadata-item", ".artdeco-entity-lockup__caption"], "salary": [],
        "link_re": r"(linkedin\.com)?/jobs/view/\d+",
        "desc": [".jobs-description__content", "#job-details"],
        "apply": ["button.jobs-apply-button:has-text('Easy Apply')"],
        "external_markers": ["Apply on company website"],
        "cities": {"Hyderabad": "Hyderabad, Telangana, India", "Bengaluru": "Bengaluru, Karnataka, India",
                   "Chennai": "Chennai, Tamil Nadu, India", "Pune": "Pune, Maharashtra, India",
                   "Singapore": "Singapore", "Kuala Lumpur": "Kuala Lumpur, Malaysia", "London": "London, United Kingdom",
                   "Netherlands": "Netherlands", "Paris": "Paris, France"},
    },
    "indeed": {
        "name": "Indeed", "login": "https://secure.indeed.com/auth",
        "search": "https://in.indeed.com/jobs?q={q}&l={loc}&fromage=3",
        "slug": "plus",
        "card": ["div.job_seen_beacon", "td.resultContent"],
        "title": ["h2.jobTitle span", "h2 a span"], "company": ["[data-testid='company-name']", ".companyName"],
        "location": ["[data-testid='text-location']", ".companyLocation"], "salary": [".salary-snippet-container"],
        "link_re": r"indeed\.com/(viewjob|rc/clk)",
        "desc": ["#jobDescriptionText"],
        "apply": ["#indeedApplyButton", "button:has-text('Apply with Indeed')", "button:has-text('Apply now')",
                  "[data-testid*=apply i] button", "button[aria-label*='Apply' i]"],
        "external_markers": ["Apply on company site"],
        "cities": {"Hyderabad": "Hyderabad, Telangana", "Bengaluru": "Bengaluru, Karnataka", "Chennai": "Chennai, Tamil Nadu",
                   "Pune": "Pune, Maharashtra"},
    },
    "foundit": {
        "name": "Foundit", "login": "https://www.foundit.in/rio/login",
        "search": "https://www.foundit.in/srp/results?query={q}&locations={loc}&experienceRanges=12~20",
        "slug": "plus",
        "card": [".srpResultCardContainer", ".cardContainer"], "title": [".jobTitle", "h3"],
        "company": [".companyName"], "location": [".details.location", ".location"], "salary": [],
        "exp": [".details.experience", ".experience"],
        "link_re": r"foundit\.in/job/", "desc": [".jobDescInfo", ".job-description"],
        "apply": ["button:has-text('Apply')", "#applyBtn"], "external_markers": ["Apply on company site"],
        "cities": {"Hyderabad": "Hyderabad", "Bengaluru": "Bangalore", "Chennai": "Chennai", "Pune": "Pune"},
    },
    "instahyre": {
        "name": "Instahyre", "login": "https://www.instahyre.com/login/",
        "search": "https://www.instahyre.com/search-jobs/?q={q}&l={loc}",
        "slug": "plus",
        "card": [".employer-block", ".opportunity"], "title": [".employer-job-name", "h3"],
        "company": [".company-name", "h2"], "location": [".employer-locations"], "salary": [],
        "link_re": r"instahyre\.com/job-", "desc": [".job-description"],
        "apply": ["button:has-text('Apply')", "button:has-text('Interested')"], "external_markers": [],
        "cities": {"Hyderabad": "Hyderabad", "Bengaluru": "Bangalore", "Chennai": "Chennai", "Pune": "Pune"},
    },
    "cutshort": {
        "name": "Cutshort", "login": "https://cutshort.io/login",
        "search": "https://cutshort.io/jobs/{q}-jobs-in-{loc}",
        "slug": "dash",
        "card": ["div[data-cy='job-card']", ".job-card"], "title": ["h3", "a h2"], "company": [".company-name", "h4"],
        "location": [".location"], "salary": [".salary"],
        "link_re": r"cutshort\.io/job/", "desc": [".job-description", "[data-cy='job-description']"],
        "apply": ["button:has-text('Apply')"], "external_markers": [],
        "cities": {"Hyderabad": "hyderabad", "Bengaluru": "bangalore-bengaluru", "Chennai": "chennai", "Pune": "pune"},
    },
    "hirist": {
        "name": "Hirist", "login": "https://www.hirist.tech/login",
        "search": "https://www.hirist.tech/search/{q}?loc={loc}&minexp=12",
        "slug": "dash",
        "card": [".job-card", "div[class*='jobCard']"], "title": ["a[href*='/j/']", "h3"], "company": [".company"],
        "location": [".location"], "salary": [],
        "link_re": r"hirist\.tech/j/", "desc": [".job-description", "[class*='description']"],
        "apply": ["button:has-text('Apply')"], "external_markers": [],
        "cities": {"Hyderabad": "hyderabad", "Bengaluru": "bangalore", "Chennai": "chennai", "Pune": "pune"},
    },
    "wellfound": {
        "name": "Wellfound (startups)", "login": "https://wellfound.com/login",
        "search": "https://wellfound.com/role/l/{q}/{loc}",
        "slug": "dash",
        "card": ["div[data-test='StartupResult']", ".styles_component__"], "title": ["a[href*='/jobs/']"],
        "company": ["h2"], "location": [], "salary": [], "link_re": r"wellfound\.com/jobs/\d+",
        "desc": ["[class*='description']"], "apply": ["button:has-text('Apply')"], "external_markers": [],
        "cities": {"Hyderabad": "hyderabad", "Bengaluru": "bangalore", "Chennai": "chennai", "Pune": "pune"},
    },
    "hiringhood": {
        "name": "Hiringhood", "login": "https://hiringhood.com/login",
        "search": "https://hiringhood.com/jobs?search={q}&location={loc}",
        "slug": "plus",
        "card": [".job-card", "div[class*='job']"], "title": ["h3", "h2", "a"], "company": [".company", "h4"],
        "location": [".location"], "salary": [], "link_re": r"hiringhood\.com/.*job",
        "desc": [".job-description", "[class*='description']"], "apply": ["button:has-text('Apply')"],
        "external_markers": [],
        "cities": {"Hyderabad": "Hyderabad", "Bengaluru": "Bangalore", "Chennai": "Chennai", "Pune": "Pune"},
    },
    "shine": {
        "name": "Shine", "login": "https://www.shine.com/myshine/login/",
        "search": "https://www.shine.com/job-search/{q}-jobs-in-{loc}?minexp=12",
        "slug": "dash",
        "card": ["div[class*='jobCard']", ".jobCard", "li.search_listing"], "title": ["h2 a", "h3 a", "a[href*='/jobs/']"],
        "company": ["[class*='companyName']", ".jobCard_jobCard_cName__"], "location": ["[class*='location']"],
        "salary": ["[class*='salary']"], "link_re": r"shine\.com/jobs/", "desc": ["[class*='jobDetail']", "#jobDescription"],
        "apply": ["button:has-text('Apply')", "a:has-text('Apply')"], "external_markers": ["Apply on company site"],
        "cities": {"Hyderabad": "hyderabad", "Bengaluru": "bangalore", "Chennai": "chennai", "Pune": "pune"},
    },
    "iimjobs": {
        "name": "iimjobs (senior roles)", "login": "https://www.iimjobs.com/login",
        "search": "https://www.iimjobs.com/search/{q}?loc={loc}&minExp=12",
        "slug": "dash",
        "card": ["div[class*='job-card']", ".jobRow", "li[class*='job']"], "title": ["a[href*='/j/']", "h3"],
        "company": ["[class*='company']"], "location": ["[class*='loc']"], "salary": [],
        "link_re": r"iimjobs\.com/j/", "desc": ["[class*='description']", "#jobDescriptionContent"],
        "apply": ["button:has-text('Apply')"], "external_markers": [],
        "cities": {"Hyderabad": "hyderabad", "Bengaluru": "bangalore", "Chennai": "chennai", "Pune": "pune"},
    },
}

QUERIES = ["lead devops engineer", "devops lead", "devops team lead", "principal devops", "devops architect",
           "devops manager", "head of devops", "platform engineering manager", "lead platform engineer",
           "sre lead", "lead site reliability engineer", "sre manager", "cloud devops lead", "staff devops engineer",
           "release engineering manager", "build and release lead", "forward deployed engineer", "ai platform engineer"]


# Login forms for automatic re-login when a saved session expires. Two-step forms (email, then
# password) are handled by `next`. If an OTP / captcha / "verify it's you" screen appears, the agent
# stops and asks you to finish the login once in a visible window — it never tries to bypass it.
LOGIN = {
    "naukri":    {"user": ["#usernameField", "input[placeholder*='Email']"], "pass": ["#passwordField", "input[type=password]"],
                  "submit": ["button[type=submit]", "button:has-text('Login')"], "next": []},
    "linkedin":  {"user": ["#username"], "pass": ["#password"], "submit": ["button[type=submit]"], "next": []},
    "indeed":    {"user": ["input[type=email]", "input[name='__email']"], "pass": ["input[type=password]"],
                  "submit": ["button[type=submit]"], "next": ["button[type=submit]"]},
    "foundit":   {"user": ["#signInName", "input[type=email]", "input[name='email']"], "pass": ["#password", "input[type=password]"],
                  "submit": ["#signInbtn", "button[type=submit]", "button:has-text('Login')"], "next": []},
    "shine":     {"user": ["#id_email_login", "input[name='email']"], "pass": ["#id_password", "input[type=password]"],
                  "submit": ["button[type=submit]", "button:has-text('Login')"], "next": []},
    "iimjobs":   {"user": ["#email", "input[name='email']"], "pass": ["#password", "input[type=password]"],
                  "submit": ["button[type=submit]", "button:has-text('Login')"], "next": []},
    "instahyre": {"user": ["#email", "input[type=email]"], "pass": ["#password", "input[type=password]"],
                  "submit": ["button[type=submit]", "button:has-text('Login')"], "next": []},
    "cutshort":  {"user": ["input[type=email]"], "pass": ["input[type=password]"], "submit": ["button[type=submit]"], "next": ["button:has-text('Continue')"]},
    "hirist":    {"user": ["input[placeholder*='Email or Mobile' i]", "input[name*=email i]", "input[type=email]"],
                  "pass": ["input[type=password]"], "submit": ["button:has-text('Login')", "button[type=submit]"], "next": []},
    "wellfound": {"user": ["#user_email", "input[type=email]"], "pass": ["#user_password", "input[type=password]"], "submit": ["input[type=submit]", "button[type=submit]"], "next": []},
    "hiringhood":{"user": ["input[type=email]", "input[name='email']"], "pass": ["input[type=password]"], "submit": ["button[type=submit]"], "next": []},
}
CHALLENGE_RE = r"otp|one[- ]time|verification code|verify (it'?s|that it'?s) you|captcha|security check|two-step|2-step|enter the code"


def search_url(portal, query, city):
    spec = PORTALS[portal]
    loc = spec["cities"].get(city)
    if loc is None:
        return None
    if spec["slug"] == "dash":
        q, l = query.replace(" ", "-").lower(), loc
    else:
        q, l = quote_plus(query), quote_plus(loc)
    return spec["search"].format(q=q, loc=l)
