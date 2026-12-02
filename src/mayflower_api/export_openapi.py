"""Write the OpenAPI contract: uv run python -m mayflower_api.export_openapi docs/openapi.json"""

import json
import sys

from .main import create_app

path = sys.argv[1] if len(sys.argv) > 1 else "docs/openapi.json"
with open(path, "w", encoding="utf-8") as f:
    json.dump(create_app(data_dir="").openapi(), f, indent=2)
    f.write("\n")
print("wrote", path)
