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
        totalInventory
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

print(f"Total Active Products Fetched: {len(all_products)}")

# Normalisasi nama brand
def normalize_brand(vendor, title):
    if not vendor:
        vendor = "Unknown"
    v = vendor.strip()
    v_upper = v.upper()
    
    # Mapping nama brand umum agar konsisten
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
        "LANGE & SOHNE": "A. Lange & Söhne"
    }
    
    for k, val in brand_map.items():
        if v_upper == k:
            return val
    
    # Cek jika judul diawali merek tertentu jika vendor generic / unknown
    t_upper = title.upper()
    for k, val in brand_map.items():
        if t_upper.startswith(k):
            return val

    # Default kapitalisasi rapi
    return v.title() if v.isupper() or v.islower() else v

# Filter: Jam yang tersedia (status ACTIVE & inventory > 0)
available_by_brand = defaultdict(list)
zero_stock_by_brand = defaultdict(list)

for p in all_products:
    title = p.get('title', '').strip()
    vendor = p.get('vendor', '').strip()
    brand = normalize_brand(vendor, title)
    
    total_inv = p.get('totalInventory', 0)
    # Cek juga variants inventory
    var_inv = sum(v['node'].get('inventoryQuantity', 0) for v in p.get('variants', {}).get('edges', []))
    inv = total_inv if total_inv is not None else var_inv

    if inv > 0:
        available_by_brand[brand].append(p)
    else:
        zero_stock_by_brand[brand].append(p)

print("\n=== RINGKASAN PRODUK TERSEDIA SAAT INI (ACTIVE & STOK > 0) ===")
sorted_brands = sorted(available_by_brand.items(), key=lambda x: len(x[1]), reverse=True)
total_available_models = sum(len(prods) for _, prods in sorted_brands)
total_available_units = sum(sum(p.get('totalInventory', 0) or 1 for p in prods) for _, prods in sorted_brands)

for brand, prods in sorted_brands:
    stock_count = sum(p.get('totalInventory', 0) or 1 for p in prods)
    print(f"- {brand}: {len(prods)} jenis / model (Total stok: {stock_count} unit)")

print(f"\nTOTAL KESELURUHAN: {len(sorted_brands)} Merek | {total_available_models} Jenis Model Jam | {total_available_units} Unit Stok")

# Print detail contoh beberapa model per brand utama
print("\n=== CONTOH MODEL DARI BRAND TERBANYAK ===")
for brand, prods in sorted_brands[:5]:
    print(f"\n{brand} ({len(prods)} model):")
    for p in prods[:5]:
        sku = p.get('variants', {}).get('edges', [{}])[0].get('node', {}).get('sku', '-')
        print(f"  • {p['title']} [SKU: {sku}]")
    if len(prods) > 5:
        print(f"  ... dan {len(prods) - 5} model lainnya.")
