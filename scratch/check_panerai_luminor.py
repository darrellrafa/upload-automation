import urllib.request
import json
import os
import re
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

# Fetch both ACTIVE and any Panerai products
queries = [
    'vendor:Panerai',
    'Panerai',
    'Luminor'
]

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
                createdAt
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

print(f"Total unique products found matching Panerai/Luminor: {len(products_map)}")

# Filter only Panerai watches (exclude straps, accessories, buckles, etc.)
panerai_watches = []
for p_id, p in products_map.items():
    title = p['title']
    vendor = p.get('vendor', '')
    p_type = p.get('productType', '')
    title_lower = title.lower()
    
    # Exclude straps / accessories / buckle / box if any
    if any(acc in title_lower for acc in ['strap', 'tali', 'buckle', 'bezel only', 'box only', 'pouch']):
        continue
    
    # Check if Panerai or Luminor in title or vendor is Panerai
    is_panerai = 'panerai' in vendor.lower() or 'panerai' in title_lower or 'luminor' in title_lower or 'radiomir' in title_lower or 'submersible' in title_lower
    if not is_panerai:
        continue
    
    panerai_watches.append(p)

print(f"Total Panerai watch listings: {len(panerai_watches)}")

# Filter specifically Luminor
luminor_watches = []
for p in panerai_watches:
    title = p['title']
    title_upper = title.upper()
    # Check if Luminor in title (or tags)
    if 'LUMINOR' in title_upper:
        luminor_watches.append(p)
    elif 'PAM' in title_upper and not any(other in title_upper for other in ['RADIOMIR', 'FERRARI']):
        # check if it's a known luminor PAM
        luminor_watches.append(p)

print(f"\nTotal Luminor watch listings: {len(luminor_watches)}")

# Detailed print of each Luminor watch
for idx, p in enumerate(luminor_watches, 1):
    status = p['status']
    inv = p.get('totalInventory', 0)
    variants = p.get('variants', {}).get('edges', [])
    sku = variants[0]['node'].get('sku') if variants else '-'
    price = variants[0]['node'].get('price') if variants else '0'
    print(f"{idx}. [{status}] (Inv: {inv}) SKU: {sku} | {p['title']} | Rp {float(price):,.0f}")
