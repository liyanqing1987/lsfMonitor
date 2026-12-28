#!/bin/bash

TEMPLATES="job
summary
"
ESURL="${ESURL:-}"
ES_USER="${ES_USER:-elastic}"
ES_PASS="${ES_PASS:-}"
ES_CERT="${ES_CERT:-}"
CONF_DIR="$(cd "$(dirname "$0")" && pwd)"

function del_template() {
    for template in $TEMPLATES
    do
        echo "del template $template"
        curl -u "$ES_USER:$ES_PASS" --cacert "$ES_CERT" -XDELETE "$ESURL/_index_template/$template"
    done
}

function add_template() {
    for template in $TEMPLATES
    do
        echo "add template $template"
        curl -u "$ES_USER:$ES_PASS" --cacert "$ES_CERT" -XPUT "$ESURL/_index_template/$template" -H 'Content-Type: application/json' --data-binary "@${CONF_DIR}/${template}.json"
    done
}

function del_index() {
    for template in $TEMPLATES
    do
        echo "del index $template"
        curl -u "$ES_USER:$ES_PASS" --cacert "$ES_CERT" -XDELETE "$ESURL/${template}-*"
    done
}

#del_index
#del_template
add_template
