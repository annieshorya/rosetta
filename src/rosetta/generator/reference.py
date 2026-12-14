"""Reference lists for the synthetic data. All emails use reserved example domains."""

FIRST_NAMES = (
    "Priya", "James", "Olivia", "Liam", "Mei", "Noah", "Aisha", "Jack", "Sofia", "Ethan",
    "Hannah", "Lucas", "Chloe", "Arjun", "Grace", "Mohammed", "Isla", "Daniel", "Ava", "Thomas",
    "Zara", "Oliver", "Emily", "Wei", "Charlotte", "Samuel", "Ruby", "Kai", "Amelia", "Ben",
    "Fatima", "Leo", "Harper", "Hiroshi", "Mia", "Aryan", "Ella", "Minh", "Lily", "Rohan",
    "Sienna", "Omar", "Matilda", "Jun", "Georgia", "Ravi", "Evie", "Tariq", "Holly", "Sam",
)

LAST_NAMES = (
    "Nair", "Smith", "Nguyen", "Williams", "Chen", "Brown", "Patel", "Jones", "Kim", "Taylor",
    "Singh", "Wilson", "Wang", "Martin", "Kaur", "Anderson", "Tran", "Thompson", "Li", "White",
    "Khan", "Harris", "Le", "Walker", "Zhang", "Robinson", "Ali", "Kelly", "O'Brien", "Murphy",
    "Sharma", "Clarke", "Ryan", "Lee", "Hall", "Young", "Gupta", "King", "Wright", "Scott",
    "Green", "Baker", "Adams", "Hill", "Campbell", "Mitchell", "Roberts", "Carter", "Phillips", "Evans",
)

EMAIL_DOMAINS = ("example.com", "example.net", "example.org", "mail.example.com")

STREETS = (
    "George St", "Smith St", "High St", "Church St", "Victoria Rd", "King St", "Station St",
    "Park Ave", "Railway Pde", "Queen St", "Elizabeth St", "Bridge Rd", "Main St", "Ocean Dr",
    "Hill St", "Albert St", "William St", "Pacific Hwy", "Beach Rd", "Union St",
)

# (suburb, state, postcode)
SUBURBS = (
    ("Parramatta", "NSW", "2150"), ("Chatswood", "NSW", "2067"), ("Bondi", "NSW", "2026"),
    ("Newtown", "NSW", "2042"), ("Blacktown", "NSW", "2148"), ("Liverpool", "NSW", "2170"),
    ("Penrith", "NSW", "2750"), ("Hornsby", "NSW", "2077"), ("Newcastle", "NSW", "2300"),
    ("Wollongong", "NSW", "2500"), ("Richmond", "VIC", "3121"), ("Fitzroy", "VIC", "3065"),
    ("Box Hill", "VIC", "3128"), ("Geelong", "VIC", "3220"), ("St Kilda", "VIC", "3182"),
    ("Footscray", "VIC", "3011"), ("Fortitude Valley", "QLD", "4006"), ("Southport", "QLD", "4215"),
    ("Toowong", "QLD", "4066"), ("Cairns", "QLD", "4870"), ("Fremantle", "WA", "6160"),
    ("Subiaco", "WA", "6008"), ("Joondalup", "WA", "6027"), ("Glenelg", "SA", "5045"),
    ("Norwood", "SA", "5067"), ("Hobart", "TAS", "7000"), ("Launceston", "TAS", "7250"),
    ("Belconnen", "ACT", "2617"), ("Darwin", "NT", "0800"), ("Palmerston", "NT", "0830"),
)

# plan code -> (service type, monthly price in cents)
PLANS = {
    "MOB-25": ("mobile", 2500),
    "MOB-45": ("mobile", 4500),
    "MOB-65": ("mobile", 6500),
    "NBN-50": ("broadband", 7500),
    "NBN-100": ("broadband", 9500),
}
PLAN_WEIGHTS = (("MOB-25", 0.25), ("MOB-45", 0.25), ("MOB-65", 0.20), ("NBN-50", 0.15), ("NBN-100", 0.15))

SEGMENT_CODES = {"consumer": "CONS", "small_business": "SMB"}
SEGMENT_VARIANTS = {"consumer": ("Consumer", "consumer", "cons"), "small_business": ("Small Business", "smb")}
STATUS_CODES = {"active": "A", "inactive": "I"}
STATUS_VARIANTS = {"active": ("Active", "1"), "inactive": ("Inactive", "0")}
EVENT_TYPE_VARIANTS = {"DATA": ("data", "Data"), "VOICE": ("voice", "Voice"), "SMS": ("sms", "Sms")}
