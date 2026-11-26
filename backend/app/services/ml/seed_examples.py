"""Starter training examples for the default categories.

These give new users sensible suggestions before they've recorded much. As soon
as a user records their own transactions, their choices outweigh these.
Keys must match the system category names in app/db/seed.py.
"""

SEED_EXAMPLES: dict[str, list[str]] = {
    # Expense
    "Food & Dining": [
        "swiggy order", "zomato order", "lunch", "dinner", "breakfast", "restaurant", "cafe coffee",
        "starbucks", "chai", "tea", "snacks", "groceries", "grocery store", "bigbasket", "blinkit",
        "zepto", "instamart", "dmart", "vegetables", "fruits", "milk", "bakery", "pizza", "dominos",
        "mcdonalds", "kfc", "burger king", "biryani", "food court", "canteen", "tiffin", "sweets",
        "ate", "eat", "eating", "ate out", "meal", "food", "pasta", "noodles", "sandwich", "burger", "fries", "momos",
        "dosa", "idli", "vada", "paratha", "thali", "samosa", "chaat", "pani puri", "rolls", "shawarma", "kebab",
        "paneer", "chicken", "mutton", "fish", "egg", "rice", "roti", "curry", "dal", "salad", "soup", "noodles",
        "ice cream", "dessert", "cake", "chocolate", "juice", "lassi", "smoothie", "coffee", "cold drink",
        "pizza hut", "subway", "haldiram", "street food", "hotel lunch", "dinner party", "brunch", "takeaway",
        "eggs", "bread", "butter", "curd", "atta", "oil", "sugar", "masala", "kirana", "provision store",
        # North Indian
        "butter chicken", "chicken tikka", "tandoori chicken", "paneer tikka", "paneer butter masala", "shahi paneer",
        "kadai paneer", "palak paneer", "dal makhani", "dal tadka", "rajma chawal", "chole bhature", "chole kulche",
        "aloo paratha", "gobi paratha", "naan", "butter naan", "kulcha", "pulao", "jeera rice", "kadhi chawal",
        "malai kofta", "korma", "rogan josh", "keema", "nihari", "haleem", "kebabs", "seekh kebab", "tikka",
        # South Indian
        "masala dosa", "rava dosa", "uttapam", "idli sambar", "medu vada", "pongal", "upma", "appam", "puttu",
        "sambar", "rasam", "curd rice", "lemon rice", "bisi bele bath", "filter coffee", "pesarattu", "chettinad",
        "hyderabadi biryani", "dum biryani", "veg biryani", "chicken biryani", "mutton biryani", "fish curry",
        "meals", "south indian meals", "banana leaf meals", "parotta", "kothu parotta",
        # West, East and street food
        "vada pav", "pav bhaji", "misal pav", "poha", "dhokla", "thepla", "khakhra", "dabeli", "sev puri", "bhel puri",
        "dahi puri", "golgappa", "kachori", "jalebi", "aloo tikki", "litti chokha", "momos", "thukpa", "kathi roll",
        "egg roll", "fish fry", "macher jhol", "rosogolla", "sandesh", "mishti doi", "puri bhaji", "frankie",
        # Sweets and desserts
        "gulab jamun", "rasgulla", "rasmalai", "kheer", "halwa", "gajar halwa", "ladoo", "barfi", "kaju katli",
        "mysore pak", "payasam", "kulfi", "falooda", "pastry", "brownie", "cupcake", "donut", "waffle", "pancake",
        "cheesecake", "pudding", "sundae", "gelato", "mithai",
        # Chinese and Asian
        "fried rice", "hakka noodles", "chowmein", "manchurian", "gobi manchurian", "chilli chicken", "chilli paneer",
        "spring rolls", "dimsum", "dumplings", "schezwan", "sushi", "ramen", "pad thai", "thai curry", "pho",
        "kimchi", "bibimbap", "korean food", "chinese food", "thai food", "baos",
        # Italian, continental and fast food
        "pizza", "margherita", "lasagna", "spaghetti", "penne", "risotto", "garlic bread", "pasta alfredo",
        "pasta arrabiata", "mac and cheese", "steak", "grilled chicken", "fish and chips", "nachos", "tacos",
        "burrito", "quesadilla", "wrap", "hot dog", "club sandwich", "sub", "croissant", "bagel", "omelette",
        "french toast", "english breakfast", "cheese burger", "veg burger", "chicken wings", "fried chicken",
        "popcorn chicken", "peri peri fries", "salad bowl", "poke bowl", "continental food",
        # Drinks and snacks
        "tea break", "masala chai", "green tea", "cold coffee", "latte", "cappuccino", "espresso", "milkshake",
        "shake", "mocktail", "fresh juice", "coconut water", "buttermilk", "chaas", "soda", "soft drink",
        "biscuits", "chips", "namkeen", "snacks", "popcorn", "nuts", "dry fruits", "fruit salad",
        # Restaurants and chains
        "domino's", "pizza hut", "burger king", "mcdonald's", "kfc", "subway", "starbucks", "chaayos", "chai point",
        "third wave coffee", "barbeque nation", "wow momo", "behrouz biryani", "faasos", "box8", "eatfit",
        "freshmenu", "taco bell", "dunkin", "baskin robbins", "naturals ice cream", "theobroma", "haldirams",
        "saravana bhavan", "a2b", "mtr", "paradise biryani", "meghana foods", "empire restaurant", "cafe",
        "restaurant bill", "dhaba", "food delivery", "dine in", "buffet",
    ],
    "Housing": [
        "rent", "house rent", "flat rent", "maintenance charges", "society maintenance", "home loan emi",
        "property tax", "plumber", "electrician", "house repair", "pg rent", "hostel fee", "deposit",
    ],
    "Transportation": [
        "uber", "ola", "rapido", "auto rickshaw", "cab", "taxi", "metro card", "metro recharge",
        "bus ticket", "petrol", "diesel", "fuel", "parking", "toll", "fastag", "car service",
        "bike service", "local train", "car insurance", "bike insurance", "auto", "commute", "home to office",
        "office cab", "bus pass", "train pass", "namma yatri", "blusmart", "tyre", "car wash", "puncture",
    ],
    "Shopping": [
        "amazon", "flipkart", "myntra", "ajio", "meesho", "nykaa", "clothes", "shoes", "shirt",
        "jeans", "dress", "electronics", "headphones", "phone case", "mobile phone", "laptop",
        "furniture", "ikea", "decathlon", "mall", "gift for", "watch", "bag", "t-shirt", "kurta", "saree",
        "sneakers", "charger", "earphones", "tv", "fridge", "washing machine", "kitchen items", "utensils", "home decor",
    ],
    "Utilities": [
        "electricity bill", "power bill", "water bill", "gas cylinder", "lpg", "piped gas",
        "internet bill", "broadband", "wifi", "jio fiber", "airtel", "mobile recharge", "phone bill",
        "postpaid bill", "dth recharge", "tata play",
    ],
    "Entertainment": [
        "movie tickets", "pvr", "inox", "bookmyshow", "concert", "game", "gaming", "steam",
        "playstation", "bowling", "amusement park", "party", "drinks", "pub", "bar", "club", "cinema",
        "film", "show tickets", "standup comedy", "museum", "zoo", "water park", "arcade", "beer", "wine",
    ],
    "Healthcare": [
        "doctor", "hospital", "clinic", "pharmacy", "medicines", "apollo pharmacy", "medplus",
        "pharmeasy", "1mg", "lab test", "blood test", "dentist", "eye checkup", "health insurance",
        "physiotherapy", "consultation fee", "medicine", "tablets", "checkup", "health checkup", "vaccine",
        "scan", "x-ray", "mri", "surgery", "specs", "glasses", "contact lenses",
    ],
    "Education": [
        "school fees", "college fees", "tuition", "coaching", "course", "udemy", "coursera",
        "books", "stationery", "exam fee", "certification", "workshop", "byjus", "unacademy",
    ],
    "Travel": [
        "flight", "flight tickets", "indigo", "air india", "train ticket", "irctc", "hotel",
        "oyo", "airbnb", "makemytrip", "goibibo", "holiday", "trip", "vacation", "visa fee",
        "luggage", "resort", "sightseeing",
    ],
    "Subscriptions": [
        "netflix", "amazon prime", "prime video", "hotstar", "disney plus", "spotify",
        "youtube premium", "apple music", "icloud", "google one", "chatgpt plus", "subscription",
        "membership", "gym membership", "zee5", "sonyliv",
    ],
    "Personal Care": [
        "haircut", "salon", "barber", "spa", "massage", "parlour", "cosmetics", "skincare",
        "grooming", "manicure", "gym", "yoga class",
    ],
    "Other Expense": [
        "misc", "miscellaneous", "donation", "charity", "fine", "penalty", "bank charges",
        "atm fee", "courier", "laundry", "dry cleaning", "pet food", "vet",
    ],
    # Income
    "Salary": ["salary", "monthly salary", "salary credited", "payroll", "pay slip", "wages", "stipend", "bonus"],
    "Freelance": ["freelance", "freelance project", "client payment", "consulting fee", "upwork", "fiverr", "contract work"],
    "Business": ["business income", "sales", "shop sales", "customer payment", "invoice paid", "revenue"],
    "Investment Income": [
        "dividend", "interest", "fd interest", "savings interest", "mutual fund redemption",
        "stock sale", "capital gains", "rental income", "zerodha", "groww",
    ],
    "Gift": ["gift", "birthday gift", "wedding gift", "gift money", "shagun", "received from parents"],
    "Refund": ["refund", "amazon refund", "flipkart refund", "cashback", "reversal", "return refund", "tax refund"],
    "Other Income": ["other income", "sold old phone", "sold", "reimbursement", "prize", "lottery", "friend paid back"],
}
