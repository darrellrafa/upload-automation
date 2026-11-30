import urllib.request
import json
import os
import re
from collections import defaultdict, Counter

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
        for e in pdata.get('edges', []):
            all_products.append(e['node'])
        page_info = pdata.get('pageInfo', {})
        has_next = page_info.get('hasNextPage', False)
        cursor = page_info.get('endCursor', None)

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
    "GÉRALD GENTA": "Gérald Genta",
    "SWATCH X AUDEMARS PIGUET": "Swatch x AP",
    "SWATCH X OMEGA": "Swatch x Omega",
    "BLANCPAIN X SWATCH": "Blancpain x Swatch",
    "LOUIS ERARD": "Louis Erard"
}

def clean_brand(vendor, title):
    v = (vendor or '').strip()
    v_up = v.upper()
    for k, val in brand_map.items():
        if v_up == k:
            return val
    t_up = title.upper()
    for k, val in brand_map.items():
        if t_up.startswith(k):
            return val
    return v.title() if v.isupper() or v.islower() else v

def is_actual_watch(p):
    pt = (p.get('productType') or '').strip().lower()
    title = (p.get('title') or '').strip()
    t_lower = title.lower()
    vendor = (p.get('vendor') or '').strip().lower()

    # Non-watch product types
    if pt in ['bags', 'shoes', 'clothing', 'fashion accessories', 'slab', 'bundle & pack', 'raw', 'jewellery']:
        # Hanya jika judul jelas jam tangan / table clock
        if any(w in t_lower for w in ['table clock', 'tambour', 'watch']):
            return True
        return False

    if vendor in ['pokemon', 'one piece', 'dragon ball', 'marvel', 'delugs', 'wolf', 'kronokeeper', 'billstone', 'rimowa', 'watch travel case', 'watch pouch']:
        return False

    # Check non-watch patterns
    non_watch_patterns = [
        r'\bcuff\s*links?\b', r'\bballpoint\b', r'\bpen\b', r'\bwallet\b', r'\bpouch\b',
        r'\btravel\s*case\b', r'\bwatch\s*roll\b', r'\bstrap\b', r'\brubber\s*strap\b',
        r'\btote\s*bag\b', r'\bbackpack\b', r'\bcap\b', r'\bhat\b', r'\bumbrella\b',
        r'\bkeyring\b', r'\bkeychain\b', r'\btrinket\s*tray\b', r'\bashtray\b',
        r'\bpassport\s*holder\b', r'\bcard\s*holder\b', r'\bcoin\b', r'\blighter\b',
        r'\bperfume\b', r'\bsunglasses\b', r'\bglasses\b', r'\bsneakers\b', r'\bshoes\b',
        r'\bpumps\b', r'\bt-shirt\b', r'\bshirt\b', r'\bsweater\b', r'\bscarf\b',
        r'\bshawl\b', r'\bsweatpants\b', r'\bdress\b', r'\bmessenger\b'
    ]
    for pat in non_watch_patterns:
        if re.search(pat, t_lower):
            if not any(w in t_lower for w in ['dial', 'automatic', 'chronograph', 'calibre', 'caliber', 'quartz', 'bezel', 'ref.']):
                return False

    if pt == 'watches':
        return True

    # Indikator spesifik jam tangan
    if any(w in t_lower for w in ['dial', 'automatic', 'chronograph', 'calibre', 'caliber', 'quartz', 'bezel', 'ref.', 'manual winding', 'watch only', 'fullset', 'size 3', 'size 4', 'size 2']):
        return True

    return True

watches_by_brand = defaultdict(list)
other_by_cat = defaultdict(list)

for p in all_products:
    inv = p.get('totalInventory')
    if inv is None:
        inv = sum(v['node'].get('inventoryQuantity', 0) for v in p.get('variants', {}).get('edges', []))
    if inv <= 0:
        continue
        
    b = clean_brand(p.get('vendor'), p.get('title'))
    if is_actual_watch(p):
        watches_by_brand[b].append(p)
    else:
        other_by_cat[b].append(p)

print("="*60)
print("=== DAFTAR JAM TANGAN TERSEDIA DI SHOPIFY (STOK > 0) ===")
print("="*60)

sorted_watches = sorted(watches_by_brand.items(), key=lambda x: len(x[1]), reverse=True)
total_w_models = sum(len(prods) for _, prods in sorted_watches)
total_w_units = sum(sum(p.get('totalInventory', 0) or 1 for p in prods) for _, prods in sorted_watches)

for b, prods in sorted_watches:
    units = sum(p.get('totalInventory', 0) or 1 for p in prods)
    print(f"{b:28}: {len(prods):3} model ({units:3} unit)")

print("-" * 60)
print(f"TOTAL JAM TANGAN: {len(sorted_watches)} Merek | {total_w_models} Model/Jenis Jam | {total_w_units} Unit")

print("\n" + "="*60)
print("=== KATEGORI PRODUK LAINNYA DI SHOPIFY (TCG, FASHION, AKSESORIS) ===")
print("="*60)
sorted_other = sorted(other_by_cat.items(), key=lambda x: len(x[1]), reverse=True)
total_o_models = sum(len(prods) for _, prods in sorted_other)
total_o_units = sum(sum(p.get('totalInventory', 0) or 1 for p in prods) for _, prods in sorted_other)
for b, prods in sorted_other:
    units = sum(p.get('totalInventory', 0) or 1 for p in prods)
    print(f"{b:28}: {len(prods):3} item  ({units:3} unit)")
print("-" * 60)
print(f"TOTAL NON-JAM   : {len(sorted_other)} Kategori | {total_o_models} Item | {total_o_units} Unit")
