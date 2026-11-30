import urllib.request
import json
import os
from collections import defaultdict

env_vars = {}
with open('.env') as f:
    for line in f:
        line = line.strip()
        if line and not line.startswith('#') and '=' in line:
            k, v = line.split('=', 1)
            env_vars[k.strip()] = v.strip().strip('"').strip("'")

store = env_vars.get('SHOPIFY_STORE_NAME')
client_id = env_vars.get('SHOPIFY_CLIENT_ID')
client_secret = env_vars.get('SHOPIFY_CLIENT_SECRET')

token_data = json.dumps({
    'client_id': client_id,
    'client_secret': client_secret,
    'grant_type': 'client_credentials'
}).encode('utf-8')

req = urllib.request.Request(
    f'https://{store}.myshopify.com/admin/oauth/access_token',
    data=token_data,
    headers={'Content-Type': 'application/json'}
)

with urllib.request.urlopen(req, timeout=15) as res:
    token = json.loads(res.read().decode('utf-8')).get('access_token')

headers = {
    'X-Shopify-Access-Token': token,
    'Content-Type': 'application/json'
}

query = """
query($cursor: String) {
  products(first: 250, query: "status:ACTIVE", after: $cursor) {
    pageInfo {
      hasNextPage
      endCursor
    }
    edges {
      node {
        id
        title
        vendor
        status
        productType
        totalInventory
        tags
        variants(first: 5) {
          edges {
            node {
              id
              sku
              price
              inventoryQuantity
            }
          }
        }
      }
    }
  }
}
"""

all_products = []
cursor = None
has_next = True

while has_next:
    variables = {"cursor": cursor} if cursor else {}
    req_gql = urllib.request.Request(
        f'https://{store}.myshopify.com/admin/api/2024-01/graphql.json',
        data=json.dumps({"query": query, "variables": variables}).encode('utf-8'),
        headers=headers
    )
    with urllib.request.urlopen(req_gql, timeout=20) as res:
        data = json.loads(res.read().decode('utf-8'))
        pdata = data.get('data', {}).get('products', {})
        edges = pdata.get('edges', [])
        for e in edges:
            all_products.append(e['node'])
        page_info = pdata.get('pageInfo', {})
        has_next = page_info.get('hasNextPage', False)
        cursor = page_info.get('endCursor', None)

# Helper untuk membedakan jam tangan vs non-jam
def is_watch_product(p):
    pt = (p.get('productType') or '').strip().lower()
    title = p.get('title', '').strip().lower()
    vendor = (p.get('vendor') or '').strip().lower()
    tags = [t.lower() for t in p.get('tags', [])]
    
    # Non-watch brands / types
    non_watch_vendors = ['pokemon', 'one piece', 'dragon ball', 'marvel', 'watch travel case', 'watch pouch', 'delugs', 'wolf', 'kronokeeper', 'billstone', 'rimowa']
    if any(nv in vendor for nv in non_watch_vendors):
        return False
        
    # Non-watch keywords in title / productType
    non_watch_keywords = [
        'booster box', 'starter deck', 'card game', 'cuff links', 'cufflinks', 'ballpoint', 'pen', 'beach bag',
        't-shirt', 'hoodie', 'jacket', 'sneakers', 'shoes', 'sandal', 'bag', 'tote', 'wallet', 'belt',
        'trinket tray', 'ashtray', 'pouch', 'travel case', 'strap', 'rubber strap', 'leather strap', 'watch winder'
    ]
    for kw in non_watch_keywords:
        # Pengecekan kata kunci non-jam jika tidak ada indikator jam tangan
        if kw in title:
            # Kecuali jika jelas ada kata jam tangan seperti 'watch'
            if not any(w in title for w in ['dial', 'mm', 'automatic', 'chronograph', 'caliber', 'quartz', 'ref.']):
                return False
                
    if 'watches' in pt or 'watch' in pt:
        return True
        
    # Cek indikator jam di judul (mm, dial, chronograph, automatic, oyster, datejust, dll)
    watch_indicators = ['dial', 'mm', 'automatic', 'chronograph', 'calibre', 'caliber', 'quartz', 'bezel', 'ref.', 'submariner', 'datejust', 'daytona', 'gmt', 'speedmaster', 'seamaster', 'luminor', 'radiomir', 'nautilus', 'aquanaut', 'royal oak', 'reverso', 'tank', 'santos']
    if any(wi in title for wi in watch_indicators):
        return True
        
    known_watch_brands = [
        'rolex', 'patek philippe', 'audemars piguet', 'richard mille', 'omega', 'tag heuer',
        'tudor', 'cartier', 'panerai', 'breitling', 'iwc', 'hublot', 'chopard', 'franck muller',
        'vacheron constantin', 'zenith', 'jaeger-lecoultre', 'girard-perregaux', 'grand seiko',
        'seiko', 'bell & ross', 'longines', 'oris', 'a. lange', 'piaget', 'corum', 'blancpain',
        'breguet', 'roger dubuis', 'venezianico', 'hautlence', 'parmigiani', 'f.p. journe',
        'h. moser', 'urwerk', 'de bethune', 'frederique constant', 'baume & mercier', 'tissot'
    ]
    if any(wb in vendor for wb in known_watch_brands):
        return True
        
    return False

brand_map = {
    "ROLEX": "Rolex",
    "PATEK PHILIPPE": "Patek Philippe",
    "AUDEMARS PIGUET": "Audemars Piguet",
    "AP": "Audemars Piguet",
    "RICHARD MILLE": "Richard Mille",
    "OMEGA": "Omega",
    "TAG HEUER": "TAG Heuer",
    "TAGHEUER": "TAG Heuer",
    "TUDOR": "Tudor",
    "CARTIER": "Cartier",
    "PANERAI": "Panerai",
    "OFFICINE PANERAI": "Panerai",
    "BREITLING": "Breitling",
    "IWC": "IWC Schaffhausen",
    "IWC SCHAFFHAUSEN": "IWC Schaffhausen",
    "HUBROT": "Hublot",
    "HUBLOT": "Hublot",
    "CHOPARD": "Chopard",
    "FRANCK MULLER": "Franck Muller",
    "FRANK MULLER": "Franck Muller",
    "VACHERON CONSTANTIN": "Vacheron Constantin",
    "ZENITH": "Zenith",
    "JAEGER-LECOULTRE": "Jaeger-LeCoultre",
    "JAEGER LECOULTRE": "Jaeger-LeCoultre",
    "JLC": "Jaeger-LeCoultre",
    "GIRARD-PERREGAUX": "Girard-Perregaux",
    "GIRARD PERREGAUX": "Girard-Perregaux",
    "GRAND SEIKO": "Grand Seiko",
    "SEIKO": "Seiko",
    "BULGARI": "Bvlgari",
    "BVLGARI": "Bvlgari",
    "BELL & ROSS": "Bell & Ross",
    "BELL AND ROSS": "Bell & Ross",
    "LONGINES": "Longines",
    "ORIS": "Oris",
    "MAURICE LACROIX": "Maurice Lacroix",
    "BAUME & MERCIER": "Baume & Mercier",
    "PIAGET": "Piaget",
    "SEVENFRIDAY": "SevenFriday",
    "CORUM": "Corum",
    "TISSOT": "Tissot",
    "MONTBLANC": "Montblanc",
    "BLANCPAIN": "Blancpain",
    "BREGUET": "Breguet",
    "A. LANGE & SOHNE": "A. Lange & Söhne",
    "A. LANGE & SÖHNE": "A. Lange & Söhne",
    "LANGE & SOHNE": "A. Lange & Söhne",
    "VENEZIANICO": "Venezianico",
    "ROGER DUBUIS": "Roger Dubuis",
    "FREDERIQUE CONSTANT": "Frederique Constant",
    "HAUTLENCE": "Hautlence",
    "PARMIGIANI FLEURIER": "Parmigiani Fleurier",
    "F.P. JOURNE": "F.P. Journe",
    "F.P JOURNE": "F.P. Journe",
    "H. MOSER & CIE": "H. Moser & Cie",
    "URWERK": "Urwerk",
    "DE BETHUNE": "De Bethune",
    "JACOB & CO.": "Jacob & Co.",
    "JACOB & CO": "Jacob & Co.",
    "GERALD GENTA": "Gérald Genta",
    "GÉRALD GENTA": "Gérald Genta"
}

def clean_brand_name(v, title):
    v_clean = (v or '').strip()
    v_up = v_clean.upper()
    for k, name in brand_map.items():
        if v_up == k:
            return name
    t_up = title.upper()
    for k, name in brand_map.items():
        if t_up.startswith(k):
            return name
    return v_clean.title() if v_clean.isupper() or v_clean.islower() else v_clean

watches_by_brand = defaultdict(list)
non_watches_by_category = defaultdict(list)

for p in all_products:
    title = p.get('title', '').strip()
    vendor = p.get('vendor', '').strip()
    inv = p.get('totalInventory') or sum(v['node'].get('inventoryQuantity', 0) for v in p.get('variants', {}).get('edges', []))
    if inv <= 0:
        continue
        
    if is_watch_product(p):
        brand = clean_brand_name(vendor, title)
        watches_by_brand[brand].append(p)
    else:
        cat = clean_brand_name(vendor, title)
        non_watches_by_category[cat].append(p)

print("=== REKAP PRODUK JAM TANGAN TERSEDIA (STOK > 0) ===")
sorted_watches = sorted(watches_by_brand.items(), key=lambda x: len(x[1]), reverse=True)
total_watch_models = sum(len(prods) for _, prods in sorted_watches)
total_watch_units = sum(sum(p.get('totalInventory', 0) or 1 for p in prods) for _, prods in sorted_watches)

for b, prods in sorted_watches:
    units = sum(p.get('totalInventory', 0) or 1 for p in prods)
    print(f"- {b}: {len(prods)} jenis / model ({units} unit)")

print(f"\nTOTAL JAM TANGAN: {len(sorted_watches)} Brand | {total_watch_models} Model | {total_watch_units} Unit Stok")

print("\n=== REKAP NON-JAM (TCG CARDS, FASHION, AKSESORIS) ===")
sorted_non_watches = sorted(non_watches_by_category.items(), key=lambda x: len(x[1]), reverse=True)
total_non_models = sum(len(prods) for _, prods in sorted_non_watches)
for b, prods in sorted_non_watches:
    units = sum(p.get('totalInventory', 0) or 1 for p in prods)
    print(f"- {b}: {len(prods)} item ({units} unit)")
print(f"TOTAL NON-JAM: {total_non_models} Item")
