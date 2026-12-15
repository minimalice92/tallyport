#!/bin/bash
# SPDX-License-Identifier: MIT
# From plaid-sync (https://github.com/mbafford/plaid-sync), Copyright (c) 2023 Matthew Bafford,
# under the MIT License (see NOTICE). Changes made in Tallyport are licensed under Apache-2.0.
if [ "$#" -ne 1 ]; then
    echo "Usage: $0 <database-file>"
    exit 1
fi
sqlite3 $1 """
    SELECT 
    created, 
    json_extract(plaid_json, '$.name') , 
    json_extract(plaid_json, '$.amount') 
    FROM 
    transactions 
    ORDER BY created DESC 
    LIMIT 10;
"""