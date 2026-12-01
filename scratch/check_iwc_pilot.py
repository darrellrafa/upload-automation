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

queries = ['vendor:IWC', 'IWC', 'Pilot', 'Big Pilot', 'Top Gun', 'Spitfire', 'Petit Prince', 'Mark XVIII', 'Mark XX']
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
                descriptionHtml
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

# Filter strictly IWC watches
iwc_watches = []
for p in products_map.values():
    title = p['title']
    title_lower = title.lower()
    vendor = (p.get('vendor') or '').lower()
    tags_str = ' '.join(p.get('tags') or []).lower()

    # Exclude straps / accessories
    if any(acc in title_lower for acc in ['strap', 'tali', 'buckle', 'box only', 'pouch']):
        continue

    is_iwc = ('iwc' in vendor or 'schaffhausen' in vendor or 'iwc' in title_lower or 'schaffhausen' in title_lower or 'iwc' in tags_str)
    if not is_iwc:
        continue

    iwc_watches.append(p)

print(f"Total IWC watches found (all statuses): {len(iwc_watches)}")

# Filter IWC Pilot watches
pilot_keywords = [
    'pilot', 'top gun', 'spitfire', 'petit prince', 'mark ', 'markx', 'miramar',
    'mojave', 'tahoe', 'woodland', 'petronas', 'amg', 'timezoner', 'flieger',
    'antoine', 'exupery', 'st exupery', 'saint exupery', 'ceratanium', 'tribute to',
    'iw32', 'iw37', 'iw38', 'iw50', 'iw39'
]

iwc_pilots = []
iwc_non_pilots = []

for p in iwc_watches:
    t = p['title'].lower()
    desc = (p.get('descriptionHtml') or '').lower()
    # Check non-pilot collections first
    if any(np in t for np in ['portugieser', 'portuguese', 'portofino', 'ingenieur', 'aquatimer', 'da vinci', 'davinci']):
        iwc_non_pilots.append(p)
        continue
    if any(pk in t for pk in pilot_keywords) or 'pilot' in desc:
        iwc_pilots.append(p)
    else:
        iwc_non_pilots.append(p)

print(f"Total IWC Pilot watches (all statuses): {len(iwc_pilots)}")
print(f"Total IWC Non-Pilot watches: {len(iwc_non_pilots)}")

active_pilots = [p for p in iwc_pilots if p['status'] == 'ACTIVE' and (p.get('totalInventory') or 0) > 0]
print(f"Total IWC Pilot ACTIVE (Ready Stock): {len(active_pilots)}")

print("\n=== ALL IWC PILOT WATCHES ===")
for idx, p in enumerate(sorted(iwc_pilots, key=lambda x: (x['status'] != 'ACTIVE', x['title'])), 1):
    v = p.get('variants', {}).get('edges', [])
    sku = v[0]['node'].get('sku') if v else '-'
    price = v[0]['node'].get('price') if v else '0'
    desc_clean = re.sub(r'<[^>]+>', ' ', p.get('descriptionHtml') or '')
    ref_match = re.search(r'(IW\d{4,6}[A-Z0-9-]*|Ref\.?\s*[A-Z0-9-]+)', desc_clean, re.IGNORECASE)
    ref_str = ref_match.group(1) if ref_match else '-'
    print(f"{idx}. [{p['status']}] (Inv:{p.get('totalInventory',0)}) SKU:{sku} | Ref:{ref_str} | {p['title']} | Rp {float(price):,.0f}")

print("\n=== CHECK NON-PILOT LIST (to verify nothing missed) ===")
for idx, p in enumerate(iwc_non_pilots, 1):
    print(f"  {idx}. [{p['status']}] {p['title']}")
