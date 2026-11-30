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

queries = ['vendor:Panerai', 'Panerai', 'Luminor']
products_map = {}

for q in queries:
    cursor = None
    while True:
        gql = """
        query($cursor: String, $query: String) {
          products(first: 250, query: $query, after: $cursor) {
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
                tags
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
        payload = json.dumps({'query': gql, 'variables': {'cursor': cursor, 'query': q}}).encode('utf-8')
        post_req = urllib.request.Request(
            f'https://{store}.myshopify.com/admin/api/2024-01/graphql.json',
            data=payload,
            headers=headers
        )
        try:
            with urllib.request.urlopen(post_req, timeout=25) as resp:
                data = json.loads(resp.read().decode('utf-8'))
                res_data = data.get('data', {}).get('products', {})
                edges = res_data.get('edges', [])
                for edge in edges:
                    node = edge['node']
                    products_map[node['id']] = node
                page_info = res_data.get('pageInfo', {})
                if page_info.get('hasNextPage'):
                    cursor = page_info.get('endCursor')
                else:
                    break
        except Exception as e:
            print(f"Error query '{q}': {e}")
            break

# Identify Luminor items
luminor_items = []
for p in products_map.values():
    title = p['title']
    title_upper = title.upper()
    title_lower = title.lower()
    vendor = p.get('vendor', '')
    
    # Exclude non-watches
    if any(acc in title_lower for acc in ['strap', 'tali', 'buckle', 'bezel only', 'box only', 'pouch', 'wallet']):
        continue
    
    # Check if Panerai
    is_panerai = 'panerai' in vendor.lower() or 'panerai' in title_lower or 'luminor' in title_lower or 'radiomir' in title_lower or 'submersible' in title_lower
    if not is_panerai:
        continue
        
    # Check if Luminor
    if 'LUMINOR' in title_upper:
        luminor_items.append(p)
    elif 'SUBMERSIBLE' in title_upper and not 'RADIOMIR' in title_upper:
        # Many Submersibles are historically Luminor Submersible
        luminor_items.append(p)
    elif 'PAM' in title_upper and not any(r in title_upper for r in ['RADIOMIR', 'FERRARI']):
        luminor_items.append(p)

print(f"Total Luminor items found: {len(luminor_items)}")

# Function to categorize submodel
def get_submodel(title):
    t = title.upper()
    
    # 1. Submersible
    if 'SUBMERSIBLE' in t:
        return 'Luminor Submersible'
    
    # 2. Luminor Due
    if 'DUE' in t:
        return 'Luminor Due'
        
    # 3. Luminor Chrono / Rattrapante / Regatta / Monopulsante
    if any(k in t for k in ['CHRONO', 'RATTRAPANTE', 'REGATTA', 'FLYBACK', 'MONOPULSANTE']):
        return 'Luminor Chrono / Flyback / Rattrapante'
        
    # 4. Luminor GMT / BiTempo
    if any(k in t for k in ['GMT', 'BITEMPO']):
        return 'Luminor GMT / BiTempo'
        
    # 5. Luminor Power Reserve
    if 'POWER RESERVE' in t:
        return 'Luminor Power Reserve'
        
    # 6. Luminor Marina
    if 'MARINA' in t:
        return 'Luminor Marina'
        
    # 7. Luminor 8 Giorni / 8 Days / 10 Days
    if any(k in t for k in ['8 GIORNI', '8 DAYS', '8DAYS', '10 DAYS', '10DAYS']):
        return 'Luminor 8/10 Days (Giorni)'
        
    # 8. Luminor Base / Logo
    if any(k in t for k in ['BASE', 'LOGO']):
        return 'Luminor Base / Logo'
        
    # 9. Luminor Quaranta
    if 'QUARANTA' in t:
        return 'Luminor Quaranta'
        
    # 10. Luminor 1950 (standard 3 Days)
    if '1950' in t:
        return 'Luminor 1950'
        
    return 'Luminor (Classic / Special Editions)'

submodel_counts_all = Counter()
submodel_counts_active = Counter()
submodel_samples = defaultdict(list)

for p in luminor_items:
    sub = get_submodel(p['title'])
    submodel_counts_all[sub] += 1
    if p['status'] == 'ACTIVE' and p.get('totalInventory', 0) > 0:
        submodel_counts_active[sub] += 1
    submodel_samples[sub].append(p)

print("\n--- RINGKASAN SUBMODEL LUMINOR DI DATABASE SHOPIFY (TOTAL SEMUA STATUS: ACTIVE, DRAFT, ARCHIVED) ---")
for sub, count in submodel_counts_all.most_common():
    act = submodel_counts_active.get(sub, 0)
    print(f"- {sub}: {count} produk (Aktif Ready Stock: {act})")

print("\n--- DETAIL CONTOH PRODUK TIAP SUBMODEL ---")
for sub, prods in submodel_samples.items():
    print(f"\nSubmodel: {sub} (Total: {len(prods)})")
    # Show up to 5 samples
    for p in prods[:5]:
        v = p.get('variants', {}).get('edges', [])
        sku = v[0]['node'].get('sku') if v else '-'
        inv = p.get('totalInventory', 0)
        status = p['status']
        print(f"  • [{status}] ({sku}) {p['title']}")
