"""Local inventory and document index. Querying never starts an index rebuild."""
import argparse
from collections import Counter
from contextlib import contextmanager
import csv
import ipaddress
import json
import os
import re
import sqlite3
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

from . import infra
from .artifacts import CLIENT_ROOT

DATA = CLIENT_ROOT / 'data'
INVENTORY_FILE = 'infra-credentials-catalog.json'
KINDS = {'server', 'service', 'site', 'bot', 'project', 'network', 'device'}
IDENTIFIER = re.compile(r'[\w.-]+(?:/[\d]{1,3})?', re.UNICODE)
ACCESS_ID = re.compile(r'[A-Za-z0-9_-]{1,60}')
DOC_SKIP = infra.SKIP | {'archive', '_archive', 'backups', 'stage', 'upgrade', 'evidence', 'work', 'data'}


def _doc_skipped(value):
    """Index only the catalog's own README/AGENTS under its otherwise private data dir."""
    parts = tuple(part.casefold() for part in Path(value).parts)
    allowed = (len(parts) >= 4 and parts[-4:-1] == ('tools', 'rkt-ai-client', 'data')
               and parts[-1] in {'readme.md', 'agents.md'})
    return any(part in DOC_SKIP for part in parts) and not allowed
SCHEMA = """
CREATE TABLE IF NOT EXISTS domains(domain TEXT PRIMARY KEY, root TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS objects(domain TEXT NOT NULL, kind TEXT NOT NULL, name TEXT NOT NULL,
    address TEXT NOT NULL, secret_ref TEXT NOT NULL, secret_source TEXT NOT NULL,
    readme TEXT NOT NULL, agents TEXT NOT NULL, source TEXT NOT NULL, line INTEGER NOT NULL,
    PRIMARY KEY(domain,kind,name));
CREATE TABLE IF NOT EXISTS aliases(domain TEXT NOT NULL, alias TEXT NOT NULL, kind TEXT NOT NULL,
    name TEXT NOT NULL, PRIMARY KEY(domain,alias,kind,name));
CREATE TABLE IF NOT EXISTS object_facts(
    domain TEXT NOT NULL, kind TEXT NOT NULL, name TEXT NOT NULL, fact TEXT NOT NULL,
    value TEXT NOT NULL, source TEXT NOT NULL, line INTEGER NOT NULL,
    PRIMARY KEY(domain,kind,name,fact));
CREATE TABLE IF NOT EXISTS sources(domain TEXT NOT NULL, path TEXT NOT NULL, stamp TEXT NOT NULL,
    text TEXT NOT NULL, id INTEGER PRIMARY KEY, UNIQUE(domain,path));
CREATE VIRTUAL TABLE IF NOT EXISTS document_search USING fts5(text, tokenize='trigram');
CREATE TABLE IF NOT EXISTS state(domain TEXT PRIMARY KEY, finished REAL NOT NULL, status TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS access_routes(
    domain TEXT NOT NULL, kind TEXT NOT NULL, name TEXT NOT NULL, route_id TEXT NOT NULL,
    via TEXT NOT NULL, method TEXT NOT NULL, purpose TEXT NOT NULL,
    credential_refs TEXT NOT NULL, source TEXT NOT NULL, credential_sources TEXT NOT NULL,
    verified_at TEXT NOT NULL, source_line INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(domain,kind,name,route_id));
CREATE TABLE IF NOT EXISTS service_credentials(
    domain TEXT NOT NULL, kind TEXT NOT NULL, name TEXT NOT NULL, credential_id TEXT NOT NULL,
    credential_ref TEXT NOT NULL, credential_type TEXT NOT NULL, status TEXT NOT NULL,
    checked_at TEXT NOT NULL, method TEXT NOT NULL, source TEXT NOT NULL, note TEXT NOT NULL,
    source_line INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(domain,credential_id));
CREATE TABLE IF NOT EXISTS object_addresses(
    domain TEXT NOT NULL, kind TEXT NOT NULL, name TEXT NOT NULL, interface_name TEXT NOT NULL,
    address TEXT NOT NULL, role TEXT NOT NULL, status TEXT NOT NULL, source TEXT NOT NULL,
    line INTEGER NOT NULL, PRIMARY KEY(domain,kind,name,interface_name,address));
CREATE TABLE IF NOT EXISTS network_snapshots(
    domain TEXT NOT NULL, path TEXT NOT NULL, snapshot_date TEXT NOT NULL, status TEXT NOT NULL,
    notes TEXT NOT NULL, PRIMARY KEY(domain,path));
CREATE TABLE IF NOT EXISTS object_relationships(
    domain TEXT NOT NULL, source_kind TEXT NOT NULL, source_name TEXT NOT NULL,
    relation TEXT NOT NULL, target_domain TEXT NOT NULL, target_kind TEXT NOT NULL,
    target_name TEXT NOT NULL, target_address TEXT NOT NULL, status TEXT NOT NULL,
    detail TEXT NOT NULL, source TEXT NOT NULL, line INTEGER NOT NULL,
    PRIMARY KEY(domain,source_kind,source_name,relation,target_domain,target_kind,
                target_name,target_address,source,line));
CREATE TABLE IF NOT EXISTS service_endpoints(
    domain TEXT NOT NULL, kind TEXT NOT NULL, name TEXT NOT NULL, endpoint_id TEXT NOT NULL,
    fqdn TEXT NOT NULL, url TEXT NOT NULL, protocol TEXT NOT NULL, address TEXT NOT NULL,
    port INTEGER, role TEXT NOT NULL, upstream TEXT NOT NULL, health_check TEXT NOT NULL,
    health_check_source TEXT NOT NULL, health_check_line INTEGER NOT NULL,
    status TEXT NOT NULL, source TEXT NOT NULL, line INTEGER NOT NULL,
    PRIMARY KEY(domain,kind,name,endpoint_id));
CREATE TABLE IF NOT EXISTS network_interfaces(
    domain TEXT NOT NULL, device_address TEXT NOT NULL, device_name TEXT NOT NULL,
    interface_name TEXT NOT NULL, description TEXT NOT NULL, mode TEXT NOT NULL,
    access_vlan TEXT NOT NULL, native_vlan TEXT NOT NULL, allowed_vlans TEXT NOT NULL,
    status TEXT NOT NULL, speed TEXT NOT NULL, channel_group TEXT NOT NULL,
    source TEXT NOT NULL, line INTEGER NOT NULL,
    PRIMARY KEY(domain,device_address,interface_name));
CREATE TABLE IF NOT EXISTS network_l3_interfaces(
    domain TEXT NOT NULL, device_address TEXT NOT NULL, device_name TEXT NOT NULL,
    interface_name TEXT NOT NULL, address TEXT NOT NULL, mask TEXT NOT NULL,
    subnet TEXT NOT NULL, helpers TEXT NOT NULL, acl TEXT NOT NULL, fhrp TEXT NOT NULL,
    source TEXT NOT NULL, line INTEGER NOT NULL,
    PRIMARY KEY(domain,device_address,interface_name));
CREATE TABLE IF NOT EXISTS network_routes(
    domain TEXT NOT NULL, device_address TEXT NOT NULL, device_name TEXT NOT NULL,
    configured_route TEXT NOT NULL, source TEXT NOT NULL, line INTEGER NOT NULL,
    PRIMARY KEY(domain,device_address,line));
CREATE TABLE IF NOT EXISTS network_links(
    domain TEXT NOT NULL, source_device TEXT NOT NULL, source_port TEXT NOT NULL,
    target_device TEXT NOT NULL, target_port TEXT NOT NULL, confidence TEXT NOT NULL,
    link_type TEXT NOT NULL, source TEXT NOT NULL, line INTEGER NOT NULL,
    PRIMARY KEY(domain,source_device,source_port,target_device,target_port,source,line));
CREATE TABLE IF NOT EXISTS network_hsrp(
    domain TEXT NOT NULL, device_address TEXT NOT NULL, device_name TEXT NOT NULL,
    interface_name TEXT NOT NULL, group_id TEXT NOT NULL, priority TEXT NOT NULL,
    state TEXT NOT NULL, active TEXT NOT NULL, standby TEXT NOT NULL, vip TEXT NOT NULL,
    source TEXT NOT NULL, line INTEGER NOT NULL,
    PRIMARY KEY(domain,device_address,interface_name,group_id));
CREATE TABLE IF NOT EXISTS network_stp_roots(
    domain TEXT NOT NULL, device_address TEXT NOT NULL, device_name TEXT NOT NULL,
    vlan TEXT NOT NULL, priority TEXT NOT NULL, root_mac TEXT NOT NULL,
    cost TEXT NOT NULL, root_port TEXT NOT NULL, source TEXT NOT NULL, line INTEGER NOT NULL,
    PRIMARY KEY(domain,device_address,vlan));
DROP VIEW IF EXISTS agent_access_route_directory;
DROP VIEW IF EXISTS agent_alias_directory;
DROP VIEW IF EXISTS agent_credential_directory;
DROP VIEW IF EXISTS agent_object_directory;
DROP VIEW IF EXISTS infrastructure_directory;
DROP VIEW IF EXISTS engineering_inventory;
DROP VIEW IF EXISTS object_directory;
DROP VIEW IF EXISTS network_device_directory;
DROP VIEW IF EXISTS network_interface_directory;
DROP VIEW IF EXISTS network_l3_interface_directory;
DROP VIEW IF EXISTS catalog_coverage;
DROP VIEW IF EXISTS credential_directory;
DROP VIEW IF EXISTS service_endpoint_completeness;
DROP VIEW IF EXISTS network_snapshot_directory;
DROP VIEW IF EXISTS network_catalog_coverage;
DROP VIEW IF EXISTS object_relationship_directory;
DROP VIEW IF EXISTS access_route_directory;
DROP VIEW IF EXISTS object_completeness;
DROP VIEW IF EXISTS object_credentials;
CREATE VIEW object_credentials AS
    SELECT sc.domain,sc.kind,sc.name,sc.credential_id,sc.credential_ref,
           sc.credential_type,sc.status,sc.checked_at,sc.method,sc.source,sc.source_line,sc.note,
           o.address AS object_address,
           CASE WHEN o.name IS NULL THEN 0 ELSE 1 END AS object_linked
    FROM service_credentials sc
    LEFT JOIN objects o ON o.domain=sc.domain AND o.kind=sc.kind AND o.name=sc.name
    UNION ALL
    SELECT ar.domain,ar.kind,ar.name,
           ar.route_id||'-'||CAST(jr.key AS TEXT) AS credential_id,jr.value AS credential_ref,
           'access_route' AS credential_type,
           CASE WHEN ar.verified_at<>'' THEN 'verified' ELSE 'not_checked' END AS status,
           ar.verified_at AS checked_at,
           ar.method,COALESCE((SELECT js.value FROM json_each(ar.credential_sources) js
                               WHERE js.key=jr.key),'') AS source,ar.source_line,
           ar.purpose AS note,o.address AS object_address,
           CASE WHEN o.name IS NULL THEN 0 ELSE 1 END AS object_linked
    FROM access_routes ar,json_each(ar.credential_refs) jr
    LEFT JOIN objects o ON o.domain=ar.domain AND o.kind=ar.kind AND o.name=ar.name;
DROP VIEW IF EXISTS object_completeness;
CREATE VIEW object_completeness AS
    SELECT o.domain,o.kind,o.name,o.address,
           CASE WHEN EXISTS(SELECT 1 FROM object_facts f WHERE f.domain=o.domain
                      AND f.kind=o.kind AND f.name=o.name AND f.fact='network_address_status'
                      AND f.value='not_applicable') THEN 'not_applicable'
                WHEN o.address<>'' THEN COALESCE((SELECT a.status FROM object_addresses a
                    WHERE a.domain=o.domain AND a.kind=o.kind AND a.name=o.name
                      AND a.interface_name='object.address' LIMIT 1),'documented')
                WHEN EXISTS(SELECT 1 FROM object_addresses a
                     WHERE a.domain=o.domain AND a.kind=o.kind AND a.name=o.name
                       AND (lower(a.role) LIKE '%candidate%' OR lower(a.role) LIKE '%proposed%'
                            OR lower(a.status) LIKE '%candidate%' OR lower(a.status) LIKE '%proposed%'))
                     THEN 'candidate_only_not_configured'
                WHEN EXISTS(SELECT 1 FROM object_addresses a
                     WHERE a.domain=o.domain AND a.kind=o.kind AND a.name=o.name)
                     THEN 'see_additional_address_records'
                WHEN EXISTS(SELECT 1 FROM service_endpoints e
                     WHERE e.domain=o.domain AND e.kind=o.kind AND e.name=o.name
                       AND (e.fqdn<>'' OR e.url<>'' OR e.address<>'')) THEN 'endpoint_only'
                WHEN o.kind='site' THEN 'site_fqdn_no_ip_recorded'
                WHEN o.kind IN ('project','bot') THEN 'not_applicable_or_inherited'
                ELSE 'not_documented' END AS address_status,
           o.readme,o.agents,COALESCE(NULLIF(o.source,''),NULLIF(o.readme,'')) AS primary_document,
            CASE WHEN o.readme='' THEN 'missing'
                 WHEN o.readme=o.source THEN 'source_is_readme'
                 WHEN (instr(o.source,'/')=0 AND instr(o.readme,'/')=0)
                      OR (substr(o.source,1,length(o.readme)-9)=substr(o.readme,1,length(o.readme)-9)
                          AND instr(substr(o.source,length(o.readme)-8),'/')=0)
                      THEN 'same_directory' ELSE 'ancestor' END AS readme_status,
            CASE WHEN o.agents='' THEN 'missing'
                 WHEN (instr(o.source,'/')=0 AND instr(o.agents,'/')=0)
                      OR (substr(o.source,1,length(o.agents)-9)=substr(o.agents,1,length(o.agents)-9)
                          AND instr(substr(o.source,length(o.agents)-8),'/')=0)
                      THEN 'same_directory' ELSE 'ancestor' END AS agents_status,
           (SELECT COUNT(DISTINCT c.credential_ref) FROM object_credentials c
             WHERE c.domain=o.domain AND c.kind=o.kind AND c.name=o.name) AS credential_count,
           CASE WHEN EXISTS(SELECT 1 FROM object_credentials c
             WHERE c.domain=o.domain AND c.kind=o.kind AND c.name=o.name)
               THEN 'catalogued' ELSE 'no_linked_credential_record' END AS credential_status,
           (SELECT COUNT(*) FROM access_routes r
             WHERE r.domain=o.domain AND r.kind=o.kind AND r.name=o.name) AS route_count,
           (SELECT COUNT(*) FROM service_endpoints e
             WHERE e.domain=o.domain AND e.kind=o.kind AND e.name=o.name) AS endpoint_count,
            CASE WHEN EXISTS(SELECT 1 FROM service_endpoints e
              WHERE e.domain=o.domain AND e.kind=o.kind AND e.name=o.name)
                  THEN 'catalogued'
                  WHEN EXISTS(SELECT 1 FROM object_facts f WHERE f.domain=o.domain
                       AND f.kind=o.kind AND f.name=o.name AND f.fact='endpoint_applicability'
                       AND f.value LIKE 'not_applicable%')
                       THEN COALESCE((SELECT f.value FROM object_facts f WHERE f.domain=o.domain
                            AND f.kind=o.kind AND f.name=o.name AND f.fact='endpoint_applicability'
                            LIMIT 1),'not_applicable_documented')
                  WHEN o.kind='service' AND lower(o.name) LIKE '%.timer'
                       THEN 'not_applicable_periodic_unit'
                  WHEN o.kind IN ('site','service') THEN 'not_documented'
                 ELSE 'not_applicable_or_inherited' END AS endpoint_status,
            (SELECT COUNT(*) FROM object_addresses a
              WHERE a.domain=o.domain AND a.kind=o.kind AND a.name=o.name) AS address_record_count,
            (SELECT COUNT(*) FROM object_relationships r
              WHERE r.domain=o.domain AND
                ((r.source_kind=o.kind AND r.source_name=o.name) OR
                 (r.target_domain=o.domain AND r.target_kind=o.kind AND r.target_name=o.name))) AS relationship_count,
           COALESCE((SELECT group_concat(x.credential_ref,' | ') FROM (
             SELECT DISTINCT c.credential_ref FROM object_credentials c
             WHERE c.domain=o.domain AND c.kind=o.kind AND c.name=o.name) x),'') AS credential_refs,
           o.source,o.line
    FROM objects o;
CREATE VIEW infrastructure_directory AS
    SELECT c.*, COALESCE(NULLIF(c.primary_document,''),NULLIF(c.readme,'')) AS entry_document,
           COALESCE((SELECT group_concat(a.interface_name||'='||a.address||' ['||a.role||'; '||a.status||']',' | ')
             FROM object_addresses a WHERE a.domain=c.domain AND a.kind=c.kind AND a.name=c.name),'')
             AS additional_addresses
    FROM object_completeness c;
CREATE VIEW engineering_inventory AS
    SELECT c.domain,c.kind,c.name,c.address,c.address_status,
           COALESCE((SELECT group_concat(a.interface_name||'='||a.address||' ['||a.role||'; '||a.status||']',' | ')
             FROM object_addresses a WHERE a.domain=c.domain AND a.kind=c.kind AND a.name=c.name),'') AS all_addresses,
            c.credential_count,c.credential_status,c.credential_refs,
            COALESCE((SELECT group_concat(x.credential_ref||' ['||x.credential_type||'; '||x.status||
                    CASE WHEN x.checked_at<>'' THEN '; checked '||x.checked_at ELSE '' END||
                    CASE WHEN x.source<>'' THEN '; source '||x.source||
                         CASE WHEN x.source_line>0 THEN ':'||x.source_line ELSE '' END ELSE '' END||']',' | ')
              FROM object_credentials x WHERE x.domain=c.domain AND x.kind=c.kind AND x.name=c.name),'')
              AS credential_summary,
            c.route_count,c.endpoint_count,
           c.endpoint_status,c.relationship_count,c.readme,c.readme_status,c.agents,c.agents_status,
           COALESCE((SELECT group_concat(f.fact||'='||f.value,'; ')
             FROM object_facts f WHERE f.domain=c.domain AND f.kind=c.kind AND f.name=c.name),'') AS facts,
            COALESCE((SELECT group_concat(r.relation||'→'||CASE WHEN r.target_name<>''
                     THEN r.target_domain||'/'||r.target_kind||'/'||r.target_name ELSE r.target_address END,' | ')
              FROM object_relationships r WHERE r.domain=c.domain AND r.source_kind=c.kind AND r.source_name=c.name),'')||
            CASE WHEN EXISTS(SELECT 1 FROM object_relationships r WHERE r.domain=c.domain
                      AND r.target_domain=c.domain AND r.target_kind=c.kind AND r.target_name=c.name)
                 THEN CASE WHEN EXISTS(SELECT 1 FROM object_relationships r WHERE r.domain=c.domain
                           AND r.source_kind=c.kind AND r.source_name=c.name) THEN ' | ' ELSE '' END||
                      COALESCE((SELECT group_concat(r.source_kind||'/'||r.source_name||'→'||r.relation,' | ')
                        FROM object_relationships r WHERE r.domain=c.domain AND r.target_domain=c.domain
                          AND r.target_kind=c.kind AND r.target_name=c.name),'')
                 ELSE '' END AS relationships,
            COALESCE((SELECT group_concat(e.endpoint_id||'='||COALESCE(NULLIF(e.url,''),NULLIF(e.fqdn,''),NULLIF(e.address,''))||
                     CASE WHEN e.port IS NOT NULL THEN ':'||e.port ELSE '' END||
                     ' ['||e.protocol||'; '||e.role||'; '||e.status||']'||
                     CASE WHEN e.upstream<>'' THEN ' upstream='||e.upstream ELSE '' END||
                     CASE WHEN e.health_check<>'' THEN ' health='||e.health_check ELSE '' END,' | ')
             FROM service_endpoints e WHERE e.domain=c.domain AND e.kind=c.kind AND e.name=c.name),'') AS endpoints,
            c.source,c.line,d.root||'/'||c.source AS source_path,
            CASE WHEN c.readme<>'' THEN d.root||'/'||c.readme ELSE '' END AS readme_path,
            CASE WHEN c.agents<>'' THEN d.root||'/'||c.agents ELSE '' END AS agents_path
    FROM object_completeness c JOIN domains d USING(domain);
CREATE VIEW object_directory AS SELECT * FROM engineering_inventory;
CREATE VIEW agent_object_directory AS
    SELECT c.domain,c.kind,c.name,c.address,c.address_status,c.all_addresses,
           c.credential_count,c.credential_status,c.route_count,c.endpoint_count,c.endpoint_status,
           c.relationship_count,c.readme,c.readme_status,c.agents,c.agents_status,
           COALESCE((SELECT group_concat(f.fact||'='||f.value,'; ')
             FROM object_facts f WHERE f.domain=c.domain AND f.kind=c.kind AND f.name=c.name
               AND lower(f.fact) NOT LIKE '%credential%'
               AND lower(f.fact) NOT LIKE '%secret%'
               AND lower(f.fact) NOT LIKE '%password%'
               AND lower(f.fact) NOT LIKE '%token%'
               AND lower(f.fact) NOT LIKE '%key%'
               AND lower(f.fact)<>'access_note'),'') AS facts,
           c.relationships,c.endpoints,c.source,c.line,c.source_path,c.readme_path,c.agents_path
    FROM engineering_inventory c;
CREATE VIEW agent_alias_directory AS
    SELECT a.domain,a.alias,o.kind,o.name,o.address,o.source,o.line,
           d.root||'/'||COALESCE(NULLIF(o.source,''),NULLIF(o.readme,'')) AS source_path
    FROM aliases a JOIN objects o
      ON o.domain=a.domain AND o.kind=a.kind AND o.name=a.name
    JOIN domains d ON d.domain=a.domain
    WHERE lower(a.alias) NOT LIKE '%credential%'
      AND lower(a.alias) NOT LIKE '%secret%'
      AND lower(a.alias) NOT LIKE '%password%'
      AND lower(a.alias) NOT LIKE '%token%'
      AND lower(a.alias) NOT LIKE '%api_key%'
      AND lower(a.alias) NOT LIKE '%.secrets%'
      AND lower(a.alias) NOT LIKE 'http%'
      AND instr(a.alias,'/')=0 AND instr(a.alias,char(92))=0
      AND NOT EXISTS(SELECT 1 FROM service_credentials sc WHERE sc.domain=a.domain
          AND lower(replace(sc.credential_ref,char(92),'/')) LIKE '%/'||lower(a.alias))
      AND NOT EXISTS(SELECT 1 FROM access_routes ar,json_each(ar.credential_refs) jr
          WHERE ar.domain=a.domain
            AND lower(replace(jr.value,char(92),'/')) LIKE '%/'||lower(a.alias))
      AND NOT EXISTS(SELECT 1 FROM objects so WHERE so.domain=a.domain
          AND lower(replace(so.secret_ref,char(92),'/')) LIKE '%/'||lower(a.alias));
CREATE VIEW network_device_directory AS
    SELECT c.domain,c.name,c.address,c.address_status,
           COALESCE((SELECT group_concat(a.interface_name||'='||a.address||' ['||a.role||'; '||a.status||']',' | ')
             FROM object_addresses a WHERE a.domain=c.domain AND a.kind='device' AND a.name=c.name),'') AS addresses,
           COALESCE((SELECT f.value FROM object_facts f WHERE f.domain=c.domain AND f.kind='device'
             AND f.name=c.name AND f.fact='identity_status' LIMIT 1),'not_documented') AS identity_status,
           COALESCE((SELECT f.value FROM object_facts f WHERE f.domain=c.domain AND f.kind='device'
             AND f.name=c.name AND f.fact IN ('vendor','manufacturer') ORDER BY f.fact LIMIT 1),'') AS vendor,
           COALESCE((SELECT f.value FROM object_facts f WHERE f.domain=c.domain AND f.kind='device'
             AND f.name=c.name AND f.fact IN ('model','device_model') ORDER BY f.fact LIMIT 1),'') AS model,
           COALESCE((SELECT group_concat(n.interface_name||'='||n.mode||' vlan '||n.access_vlan||
                    ' ['||n.status||']',' | ') FROM network_interfaces n
             WHERE n.domain=c.domain AND n.device_name=c.name),'') AS l2_interfaces,
           COALESCE((SELECT group_concat(n.interface_name||'='||n.address||'/'||n.mask||' subnet '||n.subnet,' | ')
             FROM network_l3_interfaces n WHERE n.domain=c.domain AND n.device_name=c.name),'') AS l3_interfaces,
           COALESCE((SELECT group_concat(n.configured_route,' | ') FROM network_routes n
             WHERE n.domain=c.domain AND n.device_name=c.name),'') AS configured_routes,
           COALESCE((SELECT group_concat(n.source_port||'→'||n.target_device||'/'||n.target_port||' ['||n.confidence||']',' | ')
             FROM network_links n WHERE n.domain=c.domain AND
             (n.source_device=c.name OR n.target_device=c.name OR n.source_device=c.address OR n.target_device=c.address)),'') AS links,
           c.credential_count,c.credential_refs,c.route_count,c.readme,c.readme_status,c.agents,c.agents_status,
           c.source,c.line
    FROM object_completeness c WHERE c.kind='device';
CREATE VIEW network_interface_directory AS
    SELECT n.*,
           CASE WHEN n.description<>'' THEN 'present' ELSE 'empty_in_source_record' END AS description_status,
           CASE WHEN lower(n.mode) LIKE '%trunk%' THEN 'not_applicable_trunk'
                WHEN lower(n.mode) LIKE '%routed%' THEN 'not_applicable_routed'
                WHEN n.access_vlan<>'' THEN 'present' ELSE 'empty_in_source_record' END AS access_vlan_status,
           CASE WHEN lower(n.mode) LIKE '%routed%' THEN 'not_applicable_routed'
                WHEN upper(n.native_vlan)='N/A' THEN 'not_applicable_in_source'
                WHEN n.native_vlan<>'' THEN 'present' ELSE 'empty_in_source_record' END AS native_vlan_status,
           CASE WHEN lower(n.mode) LIKE '%routed%' THEN 'not_applicable_routed'
                WHEN lower(n.mode)='access' THEN 'not_applicable_access'
                WHEN upper(n.allowed_vlans)='N/A' THEN 'not_applicable_in_source'
                WHEN n.allowed_vlans<>'' THEN 'present' ELSE 'empty_in_source_record' END AS allowed_vlans_status,
           CASE WHEN n.status<>'' THEN 'present' ELSE 'empty_in_source_record' END AS status_field_status,
           CASE WHEN n.speed<>'' THEN 'present' ELSE 'empty_in_source_record' END AS speed_status,
           CASE WHEN n.channel_group<>'' THEN 'present' ELSE 'not_present_in_source_record' END AS channel_group_status,
           COALESCE((SELECT MAX(s.snapshot_date) FROM network_snapshots s WHERE s.domain=n.domain),'') AS snapshot_date,
           COALESCE((SELECT group_concat(DISTINCT s.status) FROM network_snapshots s WHERE s.domain=n.domain),'no_snapshot_record') AS snapshot_status
    FROM network_interfaces n;
CREATE VIEW network_l3_interface_directory AS
    SELECT n.*,
           CASE WHEN n.address<>'' THEN 'present' ELSE 'empty_in_source_record' END AS address_status,
           CASE WHEN n.mask<>'' THEN 'present' ELSE 'empty_in_source_record' END AS mask_status,
           CASE WHEN n.subnet<>'' THEN 'present' ELSE 'empty_in_source_record' END AS subnet_status,
           CASE WHEN n.helpers<>'' THEN 'present' ELSE 'empty_in_source_record' END AS helpers_status,
           CASE WHEN upper(n.acl)='N/A' THEN 'not_applicable_in_source'
                WHEN n.acl<>'' THEN 'present' ELSE 'empty_in_source_record' END AS acl_status,
           CASE WHEN upper(n.fhrp)='N/A' THEN 'not_applicable_in_source'
                WHEN n.fhrp<>'' THEN 'present' ELSE 'empty_in_source_record' END AS fhrp_status,
           COALESCE((SELECT MAX(s.snapshot_date) FROM network_snapshots s WHERE s.domain=n.domain),'') AS snapshot_date,
           COALESCE((SELECT group_concat(DISTINCT s.status) FROM network_snapshots s WHERE s.domain=n.domain),'no_snapshot_record') AS snapshot_status
    FROM network_l3_interfaces n;
CREATE VIEW catalog_coverage AS
    SELECT domain,kind,COUNT(*) AS object_count,
           SUM(address<>'') AS with_primary_address,
           SUM(address_record_count>0) AS with_address_records,
           SUM(readme<>'') AS with_readme,
           SUM(readme_status IN ('source_is_readme','same_directory')) AS with_local_readme,
           SUM(readme_status='ancestor') AS with_ancestor_readme,
           SUM(agents<>'') AS with_agents,
           SUM(agents_status='same_directory') AS with_local_agents,
           SUM(agents_status='ancestor') AS with_ancestor_agents,
           SUM(credential_count>0) AS with_credentials,
           ROUND(100.0*SUM(address_record_count>0)/COUNT(*),1) AS address_record_pct,
           ROUND(100.0*SUM(readme<>'')/COUNT(*),1) AS readme_pct,
           ROUND(100.0*SUM(agents<>'')/COUNT(*),1) AS agents_pct,
           ROUND(100.0*SUM(credential_count>0)/COUNT(*),1) AS credential_coverage_pct,
           ROUND(100.0*SUM(route_count>0)/COUNT(*),1) AS access_route_pct,
           ROUND(100.0*SUM(endpoint_count>0)/COUNT(*),1) AS endpoint_pct,
           ROUND(100.0*SUM(relationship_count>0)/COUNT(*),1) AS relationship_pct,
           SUM(route_count>0) AS with_access_route,
           SUM(endpoint_count>0) AS with_endpoint,
           SUM(relationship_count>0) AS with_relationship
    FROM object_completeness GROUP BY domain,kind;
CREATE VIEW credential_directory AS
    SELECT 'metadata' AS association,c.domain,c.kind,c.name,c.credential_id,c.credential_ref,
           c.credential_type,c.status,c.checked_at,c.method,c.source,c.source_line,
           CASE WHEN c.source='' THEN 'primary_source_missing'
                WHEN c.source_line>0 THEN 'documented_exact_line'
                ELSE 'documented_file_only' END AS source_status,
           c.note,o.address AS object_address,
           CASE WHEN o.name IS NULL THEN 'unresolved_object' ELSE 'linked' END AS link_status
    FROM service_credentials c LEFT JOIN objects o
      ON o.domain=c.domain AND o.kind=c.kind AND o.name=c.name
    UNION ALL
    SELECT 'access_route' AS association,ar.domain,ar.kind,ar.name,
           ar.route_id||'-'||CAST(jr.key AS TEXT) AS credential_id,jr.value AS credential_ref,
           'access_route' AS credential_type,
           CASE WHEN ar.verified_at<>'' THEN 'verified' ELSE 'not_checked' END AS status,
           ar.verified_at AS checked_at,
           ar.method,COALESCE((SELECT js.value FROM json_each(ar.credential_sources) js
                               WHERE js.key=jr.key),ar.source) AS source,ar.source_line,
           CASE WHEN COALESCE((SELECT js.value FROM json_each(ar.credential_sources) js
                                WHERE js.key=jr.key),ar.source)<>'' AND ar.source_line>0 THEN 'documented_exact_line'
                WHEN COALESCE((SELECT js.value FROM json_each(ar.credential_sources) js
                                WHERE js.key=jr.key),ar.source)<>'' THEN 'documented_file_only'
                ELSE 'primary_source_missing' END AS source_status,
           ar.purpose AS note,o.address AS object_address,
           CASE WHEN o.name IS NULL THEN 'unresolved_object' ELSE 'linked' END AS link_status
    FROM access_routes ar,json_each(ar.credential_refs) jr
    LEFT JOIN objects o ON o.domain=ar.domain AND o.kind=ar.kind AND o.name=ar.name;
CREATE VIEW agent_credential_directory AS
    SELECT association,domain,kind,name,credential_type,status,checked_at,
           source_status,object_address,link_status
    FROM credential_directory;
CREATE VIEW access_route_directory AS
    SELECT ar.domain,ar.kind,ar.name,ar.route_id,
           COALESCE((SELECT group_concat(j.value,' → ') FROM json_each(ar.via) j),'') AS hop_path,
           ar.method,ar.purpose,
           CASE WHEN ar.verified_at<>'' THEN 'verified' ELSE 'documented_not_live_checked' END AS verification_status,
           ar.verified_at,json_array_length(ar.credential_refs) AS credential_ref_count,
           ar.credential_refs,ar.source,ar.source_line,d.root||'/'||ar.source AS source_path,
           CASE WHEN ar.source_line>0 THEN d.root||'/'||ar.source||':'||ar.source_line
                ELSE d.root||'/'||ar.source END AS source_locator
    FROM access_routes ar JOIN domains d USING(domain);
CREATE VIEW agent_access_route_directory AS
    SELECT domain,kind,name,route_id,hop_path,method,purpose,verification_status,
           verified_at,credential_ref_count,source,source_line,source_path,source_locator
    FROM access_route_directory;
CREATE VIEW service_endpoint_completeness AS
    SELECT e.*,
           CASE WHEN e.fqdn<>'' OR e.url<>'' OR e.address<>'' THEN 'documented'
                ELSE 'not_documented' END AS locator_status,
            CASE WHEN e.status='intentionally_blocked' THEN 'not_applicable_intentionally_blocked'
                 WHEN e.protocol NOT IN ('','unknown','not_specified') THEN 'documented'
                 ELSE 'not_confirmed' END AS protocol_status,
           CASE WHEN e.status='intentionally_blocked' THEN 'not_applicable_intentionally_blocked'
                WHEN e.port IS NOT NULL THEN 'documented' ELSE 'not_documented' END AS port_status,
           CASE WHEN e.role<>'' THEN 'documented' ELSE 'not_documented' END AS role_status,
           CASE WHEN e.upstream<>'' THEN 'documented'
                WHEN lower(e.role) LIKE '%proxy%' OR lower(e.role) LIKE '%frontend%'
                     OR lower(e.role) LIKE '%haproxy%' THEN 'not_documented'
                ELSE 'not_applicable_direct_endpoint' END AS upstream_status,
           CASE WHEN e.health_check<>'' THEN 'documented' ELSE 'not_documented' END AS health_check_status,
           trim((CASE WHEN e.fqdn='' AND e.url='' AND e.address='' THEN '|locator' ELSE '' END)||
                 (CASE WHEN e.protocol IN ('','unknown','not_specified') AND e.status<>'intentionally_blocked'
                       THEN '|protocol' ELSE '' END)||
                (CASE WHEN e.port IS NULL AND e.status<>'intentionally_blocked' THEN '|port' ELSE '' END)||
                (CASE WHEN e.role='' THEN '|role' ELSE '' END)||
                (CASE WHEN e.upstream='' AND (lower(e.role) LIKE '%proxy%'
                           OR lower(e.role) LIKE '%frontend%' OR lower(e.role) LIKE '%haproxy%')
                      THEN '|upstream' ELSE '' END)||
                (CASE WHEN e.health_check='' THEN '|health_check' ELSE '' END),'|') AS missing_fields
    FROM service_endpoints e;
CREATE VIEW network_snapshot_directory AS
    SELECT s.*,d.root||'/'||s.path AS source_path
    FROM network_snapshots s JOIN domains d USING(domain);
CREATE VIEW object_relationship_directory AS
    SELECT r.domain,
           r.source_kind||'/'||r.source_name AS source_object,
           r.relation,
           r.target_domain||'/'||r.target_kind||'/'||r.target_name AS target_object,
           COALESCE(NULLIF(r.target_address,''),NULLIF(t.address,''),'') AS target_address,
           r.status,r.detail,r.source,r.line
    FROM object_relationships r
    LEFT JOIN objects t ON t.domain=r.target_domain AND t.kind=r.target_kind AND t.name=r.target_name;
CREATE VIEW network_catalog_coverage AS
    SELECT d.domain,
           (SELECT COUNT(*) FROM objects o WHERE o.domain=d.domain AND o.kind='device') AS devices,
           (SELECT COUNT(*) FROM objects o WHERE o.domain=d.domain AND o.kind='network') AS network_objects,
           (SELECT COUNT(*) FROM object_addresses a WHERE a.domain=d.domain) AS address_records,
           (SELECT COUNT(*) FROM network_interfaces n WHERE n.domain=d.domain) AS interfaces_l2,
           (SELECT COUNT(*) FROM network_l3_interfaces n WHERE n.domain=d.domain) AS interfaces_l3,
           (SELECT COUNT(*) FROM network_routes n WHERE n.domain=d.domain) AS routes,
           (SELECT COUNT(*) FROM network_links n WHERE n.domain=d.domain) AS links,
           (SELECT COUNT(*) FROM network_hsrp n WHERE n.domain=d.domain) AS hsrp_groups,
           (SELECT COUNT(*) FROM network_stp_roots n WHERE n.domain=d.domain) AS stp_roots,
           (SELECT COUNT(*) FROM network_snapshots n WHERE n.domain=d.domain) AS snapshots,
           COALESCE((SELECT MAX(snapshot_date) FROM network_snapshots n WHERE n.domain=d.domain),'')
               AS newest_snapshot_date,
           COALESCE((SELECT group_concat(DISTINCT status) FROM network_snapshots n WHERE n.domain=d.domain),'')
               AS snapshot_statuses
    FROM domains d;
"""


@contextmanager
def connection(data=DATA, write=False):
    database = Path(data) / 'infrastructure.sqlite3'
    if write:
        database.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(database, timeout=5)
    else:
        db = sqlite3.connect(database.resolve().as_uri()+'?mode=ro', uri=True, timeout=0.25)
    db.row_factory = sqlite3.Row
    try:
        with db:
            yield db
    finally:
        db.close()


def _source(root, value):
    path = infra.inside(root, value, index=True)
    if not path.is_file() or not infra.eligible(path):
        raise ValueError(f'Нет текстового источника: {value}')
    return path.relative_to(root).as_posix()


def _credential_ref(root, value):
    """Keep a lexical reference to a credential file; never open or index it."""
    if not isinstance(value, str) or not re.fullmatch(r'[\w./-]+', value):
        raise ValueError('Укажите относительный путь к файлу credential')
    normalized = value.replace('\\', '/')
    parts = Path(normalized).parts
    if Path(normalized).is_absolute() or '..' in parts or not any(
            part.casefold() == '.secrets' for part in parts):
        raise ValueError('Credential reference must remain inside a .secrets directory')
    path = Path(root, *parts)
    if not path.resolve(strict=False).is_relative_to(Path(root).resolve()):
        raise ValueError('Credential reference escapes its infrastructure root')
    return '/'.join(parts)


def _inventory(data):
    return json.loads((Path(data)/INVENTORY_FILE).read_text(encoding='utf-8-sig'))


def _document_metadata(root, source, item):
    source_path = root/source
    parent = source_path.parent
    readme = item.get('readme') or (
        source_path if source_path.name.casefold() == 'readme.md' else
        next((directory/'README.md' for directory in (parent,*parent.parents)
              if directory.is_relative_to(root) and (directory/'README.md').is_file()), ''))
    agents = item.get('agents') or next(
        (directory/'AGENTS.md' for directory in (parent,*parent.parents)
         if directory.is_relative_to(root) and (directory/'AGENTS.md').is_file()), '')
    return [_source(root, value.as_posix() if isinstance(value,Path) else value)
            if value else '' for value in (readme,agents)]


def import_inventory(data=DATA):
    """Validate the operator registry, then replace its facts in one transaction."""
    inventory = _inventory(data)
    domains, objects, aliases, object_facts, access_route_rows, service_credentials = [], [], [], [], [], []
    object_relationships, service_endpoints = [], []
    network_interfaces, network_l3_interfaces, network_routes = [], [], []
    network_links, network_hsrp, network_stp_roots = [], [], []
    object_addresses, network_snapshots = [], []
    def add_alias(domain, value, kind, name):
        value=str(value or '').strip().casefold()
        if not value or infra.literal_secret(value):
            return
        # A host address is not a service/site alias: one shared IP otherwise
        # expands into every vhost and listener hosted behind that address.
        # Exact IP lookup resolves host/device/network records first and falls
        # back to a service endpoint only when no infrastructure object owns it.
        if kind in {'service','site'}:
            try:
                ipaddress.ip_network(value, strict=False)
                return
            except ValueError:
                pass
        try:
            if ipaddress.ip_address(value.split('/',1)[0]).is_loopback:
                return
        except ValueError:
            pass
        aliases.append((domain,value,kind,name))
    for domain, spec in inventory.items():
        root = Path(spec['root']).resolve(strict=True)
        domains.append((domain, str(root)))
        items = list(spec['objects'])
        for folder, depth, kind in spec.get('discover', []):
            folder = infra.inside(root, folder, index=True)
            for path in folder.glob('*/' * depth+'README.md'):
                if any(part.casefold() in DOC_SKIP for part in path.relative_to(root).parts):
                    continue
                try:
                    source = _source(root, path)
                except (OSError, ValueError):
                    continue
                if not any(item['source']==source and item['kind']==kind for item in items):
                    items.append({'name':path.parent.name, 'kind':kind, 'source':source})
        for device_spec in spec.get('devices', []):
            if isinstance(device_spec, str):
                device_spec = {'source': device_spec}
            if not isinstance(device_spec, dict) or not isinstance(device_spec.get('source'), str):
                raise ValueError(f'Некорректный источник инвентаризации устройств: {domain}')
            source = _source(root, device_spec['source'])
            name_column = device_spec.get('name_column', 'hostname')
            address_column = device_spec.get('address_column', 'ip')
            alias_columns = device_spec.get('alias_columns', [name_column])
            fallback_name_column = device_spec.get('fallback_name_column', '')
            identity_overrides = device_spec.get('identity_overrides', {})
            if not isinstance(identity_overrides, dict):
                raise ValueError(f'Некорректные identity overrides устройств: {domain}')
            unknown_values = {str(value).strip().casefold() for value in
                              device_spec.get('unknown_values', ['unknown', 'not reported', 'not_confirmed'])}
            fact_columns = device_spec.get('fact_columns', {})
            if (not isinstance(alias_columns, list) or not isinstance(fact_columns, dict)
                    or not all(isinstance(key, str) and isinstance(value, str)
                               for key, value in fact_columns.items())):
                raise ValueError(f'Некорректные поля инвентаризации устройств: {domain}')
            with (root/source).open(encoding='utf-8-sig', newline='') as file:
                rows = [(line, row) for line, row in enumerate(csv.DictReader(file), 2)
                        if row.get(address_column)]
            prepared = []
            for line, row in rows:
                address = row[address_column].strip()
                raw_name = (row.get(name_column) or '').strip()
                unresolved = not raw_name or raw_name.casefold() in unknown_values
                fallback = (row.get(fallback_name_column) or '').strip() if fallback_name_column else ''
                name = (f'{fallback} [{address}]' if fallback else f'Unidentified device [{address}]') \
                    if unresolved else raw_name
                prepared.append((line, row, name, address, unresolved))
            counts = Counter(name.casefold() for _, _, name, _, _ in prepared)
            for line, row, raw_name, address, unresolved in prepared:
                name = f'{raw_name} [{address}]' if counts[raw_name.casefold()] > 1 \
                    and not raw_name.endswith(f' [{address}]') else raw_name
                override = identity_overrides.get(address, {})
                if not isinstance(override, dict):
                    raise ValueError(f'Некорректный identity override: {domain}/{address}')
                name = override.get('name', name)
                unresolved = override.get('identity_status',
                    'unresolved' if unresolved else 'observed') == 'unresolved'
                row_aliases = []
                for column in alias_columns:
                    value = (row.get(column) or '').strip()
                    if value and value.casefold() not in unknown_values:
                        row_aliases.append(value)
                facts = [{'key': 'identity_status',
                          'value': override.get('identity_status',
                              'unresolved' if unresolved else 'observed')}]
                for column, fact_name in fact_columns.items():
                    value = (row.get(column) or '').strip()
                    if value and value.casefold() not in unknown_values:
                        facts.append({'key': fact_name, 'value': value})
                facts.extend(override.get('facts', []))
                row_aliases.extend(override.get('aliases', []))
                device_routes=list(override.get('access_routes',[]))
                default_route=device_spec.get('default_access_route')
                if default_route and not override.get('no_default_route'):
                    route=dict(default_route)
                    route['id']=route.get('id_prefix','inventory')+'-'+address.replace('.','-')
                    device_routes.append(route)
                items.append({'name': name, 'kind': 'device', 'address': address,
                              'aliases': row_aliases, 'facts': facts, 'source': source, 'line': line,
                              'readme': override.get('readme'), 'agents': override.get('agents'),
                              'access_routes':device_routes})
        for network_spec in spec.get('networks', []):
            source = _source(root, network_spec['source'])
            name_column = network_spec.get('name_column', 'subnet')
            address_column = network_spec.get('address_column', 'subnet')
            seen_networks = {str(item.get('address','')).casefold() for item in items
                             if item.get('kind') == 'network' and item.get('address')}
            with (root/source).open(encoding='utf-8-sig', newline='') as file:
                for line, row in enumerate(csv.DictReader(file), 2):
                    address = (row.get(address_column) or '').strip()
                    if not address or address.casefold() in seen_networks:
                        continue
                    name = (row.get(name_column) or address).strip()
                    facts = []
                    snapshot = network_spec.get('snapshot_date', '')
                    if snapshot:
                        facts.append({'key':'snapshot_date','value':snapshot})
                    items.append({'name':name,'kind':'network','address':address,
                                  'source':source,'line':line,'facts':facts})
                    seen_networks.add(address.casefold())
        for item in items:
            kind, name = item['kind'], item['name'].strip()
            if kind not in KINDS or not name or infra.literal_secret(name):
                raise ValueError(f'Недопустимый объект: {kind}')
            source = _source(root, item['source'])
            readme,agents = _document_metadata(root,source,item)
            address = item.get('address','')
            if address:
                ipaddress.ip_network(address, strict=False) if '/' in address else ipaddress.ip_address(address)
                address_role=item.get('address_role','primary_object_address')
                address_status=item.get('address_status','documented')
                if (not isinstance(address_role,str) or not address_role or len(address_role)>80
                        or not isinstance(address_status,str) or not address_status
                        or len(address_status)>80):
                    raise ValueError(f'Некорректная роль/статус адреса: {domain}/{kind}/{name}')
                object_addresses.append((domain,kind,name,'object.address',address,address_role,
                                         address_status,source,item.get('line',1)))
            secret = item.get('secret_ref','')
            if secret and (not re.fullmatch(r'[\w./-]+',secret) or '..' in Path(secret).parts
                           or Path(secret).is_absolute() or not item.get('secret_source')):
                raise ValueError('Укажите относительный идентификатор доступа и его документальный источник')
            secret_source = _source(root,item['secret_source']) if secret else ''
            objects.append((domain,kind,name,address,secret,secret_source,readme,agents,source,item.get('line',1)))
            item_facts = item.get('facts', [])
            if isinstance(item_facts, dict):
                item_facts = [{'key': key, 'value': value} for key, value in item_facts.items()]
            if not isinstance(item_facts, list):
                raise ValueError(f'Некорректные факты объекта: {name}')
            if (kind=='service' and name.casefold().endswith('.timer')
                    and not any(isinstance(fact,dict) and fact.get('key')=='endpoint_applicability'
                                for fact in item_facts)):
                item_facts.append({'key':'endpoint_applicability',
                                   'value':'not_applicable_periodic_unit',
                                   'source':source,'line':item.get('line',1)})
            for fact in item_facts:
                if (not isinstance(fact, dict) or not {'key','value'} <= set(fact)
                        or set(fact)-{'key','value','source','line'}):
                    raise ValueError(f'Некорректный факт объекта: {name}')
                key, value = fact['key'], fact['value']
                if (not isinstance(key, str) or not re.fullmatch(r'[a-z][a-z0-9_]{0,39}', key)
                        or not isinstance(value, str) or not value.strip() or len(value) > 240
                        or '\n' in value or '\r' in value or infra.literal_secret(value)):
                    raise ValueError(f'Недопустимое значение факта объекта: {name}/{key}')
                fact_source = _source(root, fact['source']) if fact.get('source') else source
                fact_line = fact.get('line', item.get('line',1))
                if not isinstance(fact_line,int) or fact_line < 1:
                    raise ValueError(f'Некорректная строка источника факта: {name}/{key}')
                object_facts.append((domain,kind,name,key,value.strip(),fact_source,fact_line))
            alias_values={name.casefold(),*(a.casefold() for a in item.get('aliases',[]))}
            if kind not in {'service','site'}:
                alias_values.add(address.casefold())
            for alias in alias_values - {''}:
                add_alias(domain,alias,kind,name)
            for route in item.get('access_routes',[]):
                if not isinstance(route,dict):
                    raise ValueError(f'Некорректный маршрут доступа: {name}')
                route_id=route.get('id','')
                via=route.get('via',[])
                method=route.get('method','')
                purpose=route.get('purpose','')
                if (not isinstance(route_id,str) or not ACCESS_ID.fullmatch(route_id)
                        or not isinstance(via,list) or len(via)>8
                        or any(not isinstance(hop,str) or not re.fullmatch(r'[A-Za-z0-9._-]{1,128}',hop) for hop in via)
                        or not isinstance(method,str) or not method.strip() or len(method)>600
                        or not isinstance(purpose,str) or not purpose.strip() or len(purpose)>240):
                    raise ValueError(f'Некорректное описание маршрута доступа: {name}')
                method,purpose=method.strip(),purpose.strip()
                route_source=_source(root,route.get('source',''))
                credentials=route.get('credentials',[])
                route_line=route.get('line',0)
                if not isinstance(credentials,list) or len(credentials)>8:
                    raise ValueError(f'Некорректные ссылки доступа: {name}')
                refs,credential_sources=[],[]
                for credential in credentials:
                    if not isinstance(credential,dict) or set(credential)!={'ref','source'}:
                        raise ValueError(f'Некорректная ссылка доступа: {name}')
                    ref=credential['ref']
                    if (not isinstance(ref,str) or not re.fullmatch(r'[\w./-]+',ref)
                            or '..' in Path(ref).parts or Path(ref).is_absolute()):
                        raise ValueError(f'Укажите относительную ссылку на файл доступа: {name}')
                    refs.append(ref)
                    credential_sources.append(_source(root,credential['source']))
                verified_at=route.get('verified_at','')
                if not isinstance(route_line,int) or route_line<0:
                    raise ValueError(f'Некорректная строка источника маршрута: {name}')
                if verified_at and (not isinstance(verified_at,str) or not re.fullmatch(
                        r'\d{4}-\d{2}-\d{2}(?:T\d{2}:\d{2}:\d{2}(?:Z|[+-]\d{2}:\d{2}))?',
                        verified_at)):
                    raise ValueError(f'Некорректная дата проверки доступа: {name}')
                if refs and not verified_at:
                    raise ValueError(f'Ссылки на доступ добавляются только после успешной проверки: {name}')
                access_route_rows.append((domain,kind,name,route_id,json.dumps(via,ensure_ascii=False),method,purpose,
                                          json.dumps(refs,ensure_ascii=False),route_source,
                                          json.dumps(credential_sources,ensure_ascii=False),verified_at,route_line))
        object_keys = {(kind,name) for object_domain,kind,name,*_ in objects
                       if object_domain == domain}
        device_by_address = {address:name for object_domain,kind,name,address,*_ in objects
                             if object_domain == domain and kind == 'device' and address}
        for relationship in spec.get('relationships', []):
            source_kind = relationship.get('source_kind','')
            source_name = relationship.get('source_name','').strip()
            relation = relationship.get('relation','')
            target_domain = relationship.get('target_domain',domain)
            target_kind = relationship.get('target_kind','')
            target_name = relationship.get('target_name','').strip()
            target_address = relationship.get('target_address','').strip()
            status = relationship.get('status','documented')
            detail = relationship.get('detail','').strip()
            source = _source(root,relationship.get('source',''))
            line = relationship.get('line',1)
            if ((source_kind,source_name) not in object_keys
                    or not re.fullmatch(r'[a-z][a-z0-9_]{0,39}',relation)
                    or not isinstance(line,int) or line < 1
                    or (target_kind and not re.fullmatch(r'[a-z][a-z0-9_]{0,39}',target_kind))
                    or len(status)>40 or len(detail)>500
                    or infra.literal_secret(detail)):
                raise ValueError(f'Некорректная связь объектов: {domain}/{source_name}/{relation}')
            if target_domain == domain and target_kind and (target_kind,target_name) not in object_keys:
                raise ValueError(f'Не найден целевой объект связи: {domain}/{target_kind}/{target_name}')
            object_relationships.append((domain,source_kind,source_name,relation,target_domain,
                                         target_kind,target_name,target_address,status,detail,source,line))
        for endpoint in spec.get('service_endpoints', []):
            kind = endpoint.get('kind','')
            name = endpoint.get('name','').strip()
            endpoint_id = endpoint.get('id','')
            fqdn = endpoint.get('fqdn','').strip()
            url = endpoint.get('url','').strip()
            protocol = endpoint.get('protocol','').strip().casefold()
            address = endpoint.get('address','').strip()
            port = endpoint.get('port')
            role = endpoint.get('role','').strip()
            upstream = endpoint.get('upstream','').strip()
            health_check = endpoint.get('health_check','').strip()
            status = endpoint.get('status','documented').strip()
            source = _source(root,endpoint.get('source',''))
            line = endpoint.get('line',1)
            health_check_source = _source(root,endpoint.get('health_check_source') or endpoint.get('source',''))
            health_check_line = endpoint.get('health_check_line',line)
            if ((kind,name) not in object_keys or not isinstance(endpoint_id,str)
                    or not ACCESS_ID.fullmatch(endpoint_id) or not isinstance(port,(int,type(None)))
                    or (port is not None and not 1 <= port <= 65535)
                    or not isinstance(line,int) or line<1
                    or not isinstance(health_check_line,int) or health_check_line<1
                    or protocol not in {'','http','https','tcp','udp','dns','ldaps','smtp','smtps','imap','imaps',
                                        'rtsp','turn','turns','ssh','rdp','smb','unknown','not_specified'}
                    or not role or len(role)>80 or len(upstream)>300 or len(health_check)>300
                    or len(status)>80 or len(fqdn)>253 or len(url)>500
                    or infra.literal_secret(' '.join((fqdn,url,address,upstream,health_check)))):
                raise ValueError(f'Некорректный endpoint: {domain}/{kind}/{name}/{endpoint_id}')
            service_endpoints.append((domain,kind,name,endpoint_id,fqdn,url,protocol,address,port,
                                      role,upstream,health_check,health_check_source,health_check_line,
                                      status,source,line))
            add_alias(domain,fqdn,kind,name)
            add_alias(domain,address,kind,name)
            try:
                add_alias(domain,urlsplit(url).hostname or '',kind,name)
            except ValueError:
                pass

        topology = spec.get('topology',{})
        def csv_records(key):
            value = topology.get(key)
            if not value:
                return '', []
            config = value if isinstance(value,dict) else {'source':value}
            source = _source(root,config['source'])
            snapshot_date = config.get('snapshot_date',topology.get('snapshot_date',''))
            snapshot_status = config.get('status',topology.get('status','documented_snapshot'))
            notes = config.get('notes',topology.get('notes',''))
            if snapshot_date or snapshot_status or notes:
                network_snapshots.append((domain,source,snapshot_date,snapshot_status,notes))
            with (root/source).open(encoding='utf-8-sig',newline='') as file:
                return source, [(line,row) for line,row in enumerate(csv.DictReader(file),2)]

        source, rows = csv_records('interfaces')
        for line,row in rows:
            address = (row.get('device') or '').strip()
            if address not in device_by_address:
                raise ValueError(f'Не найден network device {domain}/{address} ({source}:{line})')
            network_interfaces.append((domain,address,device_by_address[address],
                (row.get('interface') or '').strip(),(row.get('description') or '').strip(),
                (row.get('mode') or '').strip(),(row.get('access_vlan') or '').strip(),
                (row.get('native_vlan') or '').strip(),(row.get('allowed_vlans') or '').strip(),
                (row.get('status') or '').strip(),(row.get('speed') or '').strip(),
                (row.get('channel_group') or '').strip(),source,line))
        source, rows = csv_records('l3_interfaces')
        for line,row in rows:
            address = (row.get('device') or '').strip()
            if address not in device_by_address:
                raise ValueError(f'Не найден L3 network device {domain}/{address} ({source}:{line})')
            interface_address=(row.get('ip') or '').strip()
            add_alias(domain,interface_address,'device',device_by_address[address])
            subnet=(row.get('subnet') or '').strip()
            network_name=next((o_name for o_domain,o_kind,o_name,o_address,*_ in objects
                              if o_domain==domain and o_kind=='network' and o_address.casefold()==subnet.casefold()),'')
            if network_name:
                add_alias(domain,subnet,'network',network_name)
            network_l3_interfaces.append((domain,address,device_by_address[address],
                (row.get('interface') or '').strip(),interface_address,
                (row.get('mask') or '').strip(),(row.get('subnet') or '').strip(),
                (row.get('helpers') or '').strip(),(row.get('acl') or '').strip(),
                (row.get('fhrp') or '').strip(),source,line))
        source, rows = csv_records('routes')
        for line,row in rows:
            address = (row.get('device') or '').strip()
            if address not in device_by_address:
                raise ValueError(f'Не найден route device {domain}/{address} ({source}:{line})')
            network_routes.append((domain,address,device_by_address[address],
                (row.get('configured_static_route') or '').strip(),source,line))
        source, rows = csv_records('links')
        for line,row in rows:
            network_links.append((domain,(row.get('source') or '').strip(),
                (row.get('source_port') or '').strip(),(row.get('target') or '').strip(),
                (row.get('target_port') or '').strip(),(row.get('confidence') or '').strip(),
                (row.get('kind') or '').strip(),source,line))
        source, rows = csv_records('hsrp')
        for line,row in rows:
            address = (row.get('device') or '').strip()
            if address not in device_by_address:
                raise ValueError(f'Не найден HSRP device {domain}/{address} ({source}:{line})')
            add_alias(domain,(row.get('vip') or '').strip(),'device',device_by_address[address])
            network_hsrp.append((domain,address,device_by_address[address],
                (row.get('interface') or '').strip(),(row.get('group') or '').strip(),
                (row.get('priority') or '').strip(),(row.get('state') or '').strip(),
                (row.get('active') or '').strip(),(row.get('standby') or '').strip(),
                (row.get('vip') or '').strip(),source,line))
        source, rows = csv_records('stp_roots')
        for line,row in rows:
            address = (row.get('device') or '').strip()
            if address not in device_by_address:
                raise ValueError(f'Не найден STP device {domain}/{address} ({source}:{line})')
            network_stp_roots.append((domain,address,device_by_address[address],
                (row.get('vlan') or '').strip(),(row.get('priority') or '').strip(),
                (row.get('root_mac') or '').strip(),(row.get('cost') or '').strip(),
                (row.get('root_port') or '').strip(),source,line))
        for item in spec.get('addresses', []):
            kind,name=item.get('kind',''),item.get('name','').strip()
            interface=(item.get('interface','') or '').strip()
            address=(item.get('address','') or '').strip()
            role=(item.get('role','') or '').strip()
            status=(item.get('status','documented') or '').strip()
            source=_source(root,item.get('source',''))
            line=item.get('line',1)
            if ((kind,name) not in object_keys or not interface or not role or not status
                    or not isinstance(line,int) or line<1 or len(role)>80 or len(status)>80
                    or infra.literal_secret(address)):
                raise ValueError(f'Некорректный адрес объекта: {domain}/{kind}/{name}/{interface}')
            ipaddress.ip_network(address,strict=False) if '/' in address else ipaddress.ip_address(address)
            object_addresses.append((domain,kind,name,interface,address,role,status,source,line))
            add_alias(domain,address,kind,name)
        credential_items = spec.get('service_credentials', [])
        if not isinstance(credential_items, list) or len(credential_items) > 500:
            raise ValueError(f'Некорректный список credential metadata: {domain}')
        for credential in credential_items:
            if not isinstance(credential, dict):
                raise ValueError(f'Некорректная запись credential metadata: {domain}')
            credential_id = credential.get('id', '')
            kind = credential.get('kind', 'unresolved')
            name = credential.get('name', '').strip()
            ref = _credential_ref(root, credential.get('ref', ''))
            credential_type = credential.get('type', '').strip()
            status = credential.get('status', '')
            checked_at = credential.get('checked_at', '')
            method = credential.get('method', '').strip()
            note = credential.get('note', '').strip()
            source = _source(root, credential['source']) if credential.get('source') else ''
            source_line = credential.get('line',0)
            if (not isinstance(credential_id, str) or not ACCESS_ID.fullmatch(credential_id)
                    or (kind not in KINDS and kind != 'unresolved') or not name
                    or not credential_type or len(credential_type) > 120
                    or status not in {'verified','rejected','unreachable','not_checked',
                                      'unmapped','inaccessible','partial'}
                    or not isinstance(source_line,int) or source_line<0
                    or len(method) > 320 or len(note) > 400
                    or infra.literal_secret(method) or infra.literal_secret(note)):
                raise ValueError(f'Некорректная запись credential metadata: {credential_id}')
            if checked_at and (not isinstance(checked_at, str) or not re.fullmatch(
                    r'\d{4}-\d{2}-\d{2}(?:T\d{2}:\d{2}:\d{2}(?:Z|[+-]\d{2}:\d{2}))?',checked_at)):
                raise ValueError(f'Некорректная дата проверки credential: {credential_id}')
            if status in {'verified','rejected','unreachable'} and (not checked_at or not method):
                raise ValueError(f'Для проверенного credential нужны дата и метод: {credential_id}')
            service_credentials.append((domain,kind,name,credential_id,ref,credential_type,status,
                                        checked_at,method,source,note,source_line))
        # Keep a convenient object-level quick link when there is exactly one
        # credential record; the normalized service_credentials rows remain the
        # authoritative list whenever an object has multiple credentials.
        by_object={}
        for credential in credential_items:
            if (credential.get('kind') != 'unresolved'
                    and credential.get('status') not in {'rejected','unmapped','inaccessible','unreachable'}):
                by_object.setdefault((credential['kind'],credential['name']),[]).append(credential)
        for item in items:
            for route in item.get('access_routes',[]):
                for credential in route.get('credentials',[]):
                    by_object.setdefault((item['kind'],item['name']),[]).append({
                        'ref':credential['ref'],
                        'source':credential.get('source') or route.get('source','')})
        for index,row in enumerate(objects):
            if row[0] != domain or row[4]:
                continue
            credentials=by_object.get((row[1],row[2]),[])
            refs={credential['ref']:credential.get('source','') for credential in credentials}
            if len(refs)==1:
                ref,credential_source=next(iter(refs.items()))
                objects[index]=(*row[:4],ref,
                    _source(root,credential_source) if credential_source else '',*row[6:])
    with connection(data,write=True) as db:
        db.execute('PRAGMA journal_mode=WAL')
        for table,column in (('access_routes','source_line'),
                             ('service_credentials','source_line'),
                             ('service_endpoints','health_check_source'),
                             ('service_endpoints','health_check_line')):
            columns={row['name'] for row in db.execute(f'PRAGMA table_info({table})')}
            definitions={'source_line':'INTEGER NOT NULL DEFAULT 0',
                         'health_check_source':"TEXT NOT NULL DEFAULT ''",
                         'health_check_line':'INTEGER NOT NULL DEFAULT 1'}
            if columns and column not in columns:
                db.execute(f'ALTER TABLE {table} ADD COLUMN {column} {definitions[column]}')
        db.executescript(SCHEMA)
        db.executemany('INSERT OR REPLACE INTO domains VALUES (?,?)',domains)
        db.execute('DELETE FROM access_routes')
        db.execute('DELETE FROM service_credentials')
        db.execute('DELETE FROM object_relationships')
        db.execute('DELETE FROM service_endpoints')
        db.execute('DELETE FROM network_interfaces')
        db.execute('DELETE FROM network_l3_interfaces')
        db.execute('DELETE FROM network_routes')
        db.execute('DELETE FROM network_links')
        db.execute('DELETE FROM network_hsrp')
        db.execute('DELETE FROM network_stp_roots')
        db.execute('DELETE FROM object_addresses')
        db.execute('DELETE FROM network_snapshots')
        db.execute('DELETE FROM aliases')
        db.execute('DELETE FROM objects')
        db.execute('DELETE FROM object_facts')
        db.executemany('INSERT OR IGNORE INTO objects VALUES (?,?,?,?,?,?,?,?,?,?)',objects)
        db.executemany('INSERT OR IGNORE INTO aliases VALUES (?,?,?,?)',aliases)
        db.executemany('INSERT OR REPLACE INTO object_facts VALUES (?,?,?,?,?,?,?)',object_facts)
        db.executemany('INSERT OR REPLACE INTO access_routes VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',access_route_rows)
        db.executemany('INSERT OR REPLACE INTO service_credentials VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',
                       service_credentials)
        db.executemany('INSERT OR REPLACE INTO object_relationships VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',
                       object_relationships)
        db.executemany('''INSERT OR REPLACE INTO service_endpoints
            (domain,kind,name,endpoint_id,fqdn,url,protocol,address,port,role,upstream,health_check,
             health_check_source,health_check_line,status,source,line)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                       service_endpoints)
        db.executemany('INSERT OR REPLACE INTO network_interfaces VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                       network_interfaces)
        db.executemany('INSERT OR REPLACE INTO network_l3_interfaces VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',
                       network_l3_interfaces)
        db.executemany('INSERT OR REPLACE INTO network_routes VALUES (?,?,?,?,?,?)',network_routes)
        db.executemany('INSERT OR REPLACE INTO network_links VALUES (?,?,?,?,?,?,?,?,?)',network_links)
        db.executemany('INSERT OR REPLACE INTO network_hsrp VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',network_hsrp)
        db.executemany('INSERT OR REPLACE INTO network_stp_roots VALUES (?,?,?,?,?,?,?,?,?,?)',
                       network_stp_roots)
        db.executemany('INSERT OR REPLACE INTO object_addresses VALUES (?,?,?,?,?,?,?,?,?)',
                       object_addresses)
        db.executemany('INSERT OR REPLACE INTO network_snapshots VALUES (?,?,?,?,?)',network_snapshots)
    return len(objects)


def _paths(root,spec):
    paths={item['source'] for item in spec['objects']}
    paths.update(item.get(key,'') for item in spec['objects'] for key in ('readme','agents')
                 if item.get(key))
    paths.update(value if isinstance(value, str) else value.get('source', '')
                 for value in spec.get('devices', []) if isinstance(value, (str, dict)))
    for value in spec.get('devices', []):
        if isinstance(value, dict):
            for override in value.get('identity_overrides', {}).values():
                paths.update(override.get(key,'') for key in ('readme','agents') if override.get(key))
                paths.update(fact.get('source','') for fact in override.get('facts',[])
                             if isinstance(fact,dict) and fact.get('source'))
    for collection in ('networks','relationships','service_endpoints','access_routes'):
        paths.update(item.get('source','') for item in spec.get(collection,[]) if item.get('source'))
    paths.update(item.get('health_check_source','') for item in spec.get('service_endpoints',[])
                 if item.get('health_check_source'))
    paths.update(item.get('source','') for item in spec.get('service_credentials',[])
                 if item.get('source'))
    paths.update((path if isinstance(path,str) else path.get('source',''))
                 for path in spec.get('topology',{}).values() if path)
    paths.update(item.get('source','') for item in spec.get('addresses',[]) if item.get('source'))
    paths.update(item.get('source','') for item in spec.get('service_credentials',[])
                 if item.get('source'))
    for item in spec['objects']:
        for route in item.get('access_routes',[]):
            if route.get('source'):
                paths.add(route['source'])
            paths.update(credential.get('source','') for credential in route.get('credentials',[])
                         if credential.get('source'))
    for folder,depth,_ in spec.get('discover',[]):
        parent=infra.inside(root,folder,index=True)
        for pattern in ('README.md','AGENTS.md'):
            paths.update(p.relative_to(root).as_posix() for p in parent.glob('*/'*depth+pattern))
    for folder in spec.get('index',[]):
        directory=infra.inside(root,folder,index=True)
        paths.update(p.relative_to(root).as_posix() for p in directory.iterdir() if p.suffix.lower() in ('.md','.txt'))
    return paths


def rebuild(data=DATA):
    """Check selected documents; update only changed texts in batches."""
    for domain,spec in _inventory(data).items():
        root=Path(spec['root']).resolve(strict=True)
        with connection(data,write=True) as db:
            db.execute("INSERT OR REPLACE INTO state VALUES (?,?,'building')",(domain,time.time()))
        with connection(data) as db:
            old={row['path']:row for row in db.execute('SELECT id,path,stamp FROM sources WHERE domain=?',(domain,))}
        seen=set()
        changes=[]
        for value in sorted(_paths(root,spec)):
            try:
                if _doc_skipped(value):
                    continue
                path=_source(root,value)
                source=root/path
                signature=json.dumps(infra.stamp(source))
                seen.add(path)
                if path in old and old[path]['stamp']==signature:
                    continue
                text=infra.file_text(source)
                if text is not None:
                    changes.append((path,signature,text))
                else:
                    seen.discard(path)
            except (OSError,ValueError):
                continue
        with connection(data,write=True) as db:
            for path in old.keys()-seen:
                db.execute('DELETE FROM document_search WHERE rowid=?',(old[path]['id'],))
                db.execute('DELETE FROM sources WHERE id=?',(old[path]['id'],))
            for path,signature,text in changes:
                row=db.execute('''INSERT INTO sources(domain,path,stamp,text) VALUES (?,?,?,?)
                    ON CONFLICT(domain,path) DO UPDATE SET stamp=excluded.stamp,text=excluded.text RETURNING id''',
                    (domain,path,signature,text)).fetchone()
                db.execute('DELETE FROM document_search WHERE rowid=?',(row['id'],))
                db.execute('INSERT INTO document_search(rowid,text) VALUES (?,?)',(row['id'],text))
            db.execute("INSERT OR REPLACE INTO state VALUES (?,?,'ready')",(domain,time.time()))


def _excerpt(path, query, line=1):
    text=infra.file_text(path)
    if not text:
        return ''
    lines=text.splitlines()
    terms={query.strip().casefold(),*(x.casefold() for x in IDENTIFIER.findall(query))}-{''}
    def safe(line):
        return '.secrets' not in line.casefold() and not infra.literal_secret(line)
    matches=[(number,text) for number,text in enumerate(lines,1) if safe(text)
             and (query.casefold() in text.casefold() if line==0 else any(term in text.casefold() for term in terms))]
    if not matches and 0<line<=len(lines) and safe(lines[line-1]):
        matches=[(line,lines[line-1])]
    return '\n'.join(f'{path}:{number}: {text.strip()[:360]}' for number,text in matches[:3])


def _credential_markers(db, domain):
    """Return internal match tokens used only to keep credential references out of model output."""
    refs = {row['credential_ref'] for row in db.execute(
        'SELECT credential_ref FROM service_credentials WHERE domain=?', (domain,))
        if row['credential_ref']}
    for row in db.execute('SELECT credential_refs FROM access_routes WHERE domain=?', (domain,)):
        try:
            refs.update(value for value in json.loads(row['credential_refs'] or '[]')
                        if isinstance(value, str) and value)
        except (TypeError, ValueError):
            continue
    refs.update(row['secret_ref'] for row in db.execute(
        'SELECT secret_ref FROM objects WHERE domain=?', (domain,)) if row['secret_ref'])
    markers = set()
    for ref in refs:
        normalized = ref.replace('\\', '/').casefold()
        markers.add(normalized)
        markers.add(normalized.replace('/', '\\'))
        basename = normalized.rsplit('/', 1)[-1]
        if len(basename) >= 8 and any(char in basename for char in '._-'):
            markers.add(basename)
    return tuple(sorted(markers, key=len, reverse=True))


def _safe_model_output(value, credential_markers):
    """Remove credential-bearing lines from both catalogue cards and FTS excerpts."""
    safe_lines = []
    for line in value.splitlines():
        folded = line.casefold()
        if '.secrets' in folded or infra.literal_secret(line) or any(marker in folded for marker in credential_markers):
            continue
        safe_lines.append(line)
    return '\n'.join(safe_lines)


class Catalog:
    def __init__(self,space,data=None):
        self.domain=space['domain']
        self.scope=str(space['id'])
        self.root=Path(space['root']).resolve()
        self.data=DATA if data is None else Path(data)
        self._evidence={}

    def _excerpt(self,path,query,line):
        key=(path,query,line)
        signature=infra.stamp(path)
        cached=self._evidence.get(key)
        if cached and cached[0]==signature:
            return cached[1]
        text=_excerpt(path,query,line)
        if len(self._evidence)>=64:
            self._evidence.pop(next(iter(self._evidence)))
        self._evidence[key]=(signature,text)
        return text

    def _boundary(self,db):
        row=db.execute('SELECT root FROM domains WHERE domain=?',(self.domain,)).fetchone()
        return row and self.root.is_relative_to(Path(row['root']))

    def _credential_file_path(self,reference):
        """Return a validated credential-file path, never read the file contents."""
        try:
            relative=_credential_ref(self.root,reference)
            return str(self.root/Path(relative))
        except (TypeError,ValueError,OSError):
            return ''

    def lookup(self,query,base=None,exact=False,limit=8):
        query=query.strip()
        if not query or infra.literal_secret(query):
            return ''
        try:
            query_ip=ipaddress.ip_address(query).compressed.casefold()
            ip_values=tuple(dict.fromkeys((query.casefold(),query_ip)))
        except ValueError:
            query_ip=''
            ip_values=()
        base=infra.inside(self.root,base or '.',index=True)
        try:
            with connection(self.data) as db:
                if not self._boundary(db):
                    return ''
                credential_markers = _credential_markers(db,self.domain)
                domain_root=Path(db.execute('SELECT root FROM domains WHERE domain=?',(self.domain,)).fetchone()['root'])
                tokens={t.strip('.,;:!?()[]{}<>').casefold()
                        for t in IDENTIFIER.findall(query)
                        if t.strip('.,;:!?()[]{}<>')}|{query.casefold()}
                tokens=sorted(tokens,key=lambda value:(value!=query.casefold(),-len(value)))[:32]
                marks=','.join('?'*len(tokens))
                address_match=''
                address_params=[]
                if query_ip:
                    ip_marks=','.join('?'*len(ip_values))
                    address_match=f'''OR (
                        o.kind IN ('server','device','network') AND
                        (lower(o.address) IN ({ip_marks}) OR EXISTS(
                            SELECT 1 FROM object_addresses x WHERE x.domain=o.domain
                              AND x.kind=o.kind AND x.name=o.name
                              AND lower(substr(x.address,1,instr(x.address||'/', '/')-1)) IN ({ip_marks})))
                    ) OR (
                        NOT EXISTS(SELECT 1 FROM objects h WHERE h.domain=o.domain
                          AND h.kind IN ('server','device','network') AND
                          (lower(h.address) IN ({ip_marks}) OR EXISTS(
                            SELECT 1 FROM object_addresses hx WHERE hx.domain=h.domain
                              AND hx.kind=h.kind AND hx.name=h.name
                              AND lower(substr(hx.address,1,instr(hx.address||'/', '/')-1)) IN ({ip_marks}))))
                        AND EXISTS(SELECT 1 FROM service_endpoints e WHERE e.domain=o.domain
                          AND e.kind=o.kind AND e.name=o.name AND lower(e.address) IN ({ip_marks}))
                    )'''
                    address_params=[*ip_values,*ip_values,*ip_values,*ip_values,*ip_values]
                rows=db.execute(f'''SELECT DISTINCT o.kind,o.name,o.address,
                        o.readme,o.agents,o.source,o.line
                    FROM objects o
                    WHERE o.domain=? AND (lower(o.name) IN ({marks}) OR
                        EXISTS(SELECT 1 FROM aliases a WHERE a.domain=o.domain AND a.kind=o.kind
                            AND a.name=o.name AND a.alias IN ({marks})) OR
                        EXISTS(SELECT 1 FROM object_facts f WHERE f.domain=o.domain AND f.kind=o.kind
                            AND f.name=o.name AND lower(f.value) IN ({marks})
                            AND lower(f.fact) NOT LIKE '%credential%' AND lower(f.fact) NOT LIKE '%secret%'
                            AND lower(f.fact) NOT LIKE '%password%' AND lower(f.fact) NOT LIKE '%token%'
                            AND lower(f.fact) NOT LIKE '%key%' AND lower(f.fact)<>'access_note'))
                        {address_match}
                    ORDER BY CASE WHEN lower(o.name)=? THEN 0 ELSE 1 END,
                        CASE WHEN lower(o.address)=? THEN 0 ELSE 1 END,
                        CASE WHEN EXISTS(SELECT 1 FROM object_addresses x WHERE x.domain=o.domain
                            AND x.kind=o.kind AND x.name=o.name AND x.address=? AND x.role LIKE '%vip%')
                            THEN 0 ELSE 1 END,
                        CASE o.kind WHEN 'server' THEN 0 WHEN 'device' THEN 1 WHEN 'service' THEN 2
                            WHEN 'site' THEN 3 WHEN 'network' THEN 4 ELSE 5 END,o.name
                    LIMIT 48''',(self.domain,*tokens,*tokens,*tokens,
                                   *address_params,query.casefold(),query.casefold(),query.casefold()))
                hits=[]
                credential_lines_by_hit=[]
                for row in rows:
                    try:
                        source=infra.inside(self.root,domain_root/row['source'],index=True)
                        if not source.is_relative_to(base):
                            continue
                        evidence=self._excerpt(source,' '.join(filter(None,(row['name'],row['address']))),row['line'])
                        if evidence:
                            title=' · '.join(filter(None,(row['kind'],row['name'],row['address'])))
                            route_lines=[]
                            current_credential_lines=[]
                            facts = db.execute('''SELECT fact,value,source,line FROM object_facts
                                WHERE domain=? AND kind=? AND name=?
                                  AND lower(fact) NOT LIKE '%credential%'
                                  AND lower(fact) NOT LIKE '%secret%'
                                  AND lower(fact) NOT LIKE '%password%'
                                  AND lower(fact) NOT LIKE '%token%'
                                  AND lower(fact) NOT LIKE '%key%'
                                  AND lower(fact)<>'access_note'
                                ORDER BY fact''',
                                (self.domain,row['kind'],row['name'])).fetchall()
                            if facts:
                                values = '; '.join(f'{fact["fact"]}={fact["value"]}' for fact in facts)
                                fact_sources = sorted({f'{domain_root/fact["source"]}:{fact["line"]}'
                                                       for fact in facts})
                                route_lines.append('Inventory facts: '+values+'; source: '+', '.join(fact_sources))
                            for access in db.execute('''SELECT via,method,purpose,source,source_line,verified_at,
                                    credential_refs,json_array_length(credential_refs) AS credential_count FROM access_routes
                                    WHERE domain=? AND kind=? AND name=? ORDER BY route_id''',
                                    (self.domain,row['kind'],row['name'])):
                                route_source=infra.inside(self.root,domain_root/access['source'],index=True)
                                if not route_source.is_file():
                                    continue
                                hops=json.loads(access['via'])
                                path=' → '.join((*hops,row['name']))
                                check=('read-only connection verified '+access['verified_at'] if access['verified_at']
                                       else 'documented route; this route has not been verified in this session')
                                credential_note=(f'; {access["credential_count"]} credential reference(s) recorded'
                                                 if access['credential_count'] else '')
                                route_locator=(f'{route_source}:{access["source_line"]}' if access['source_line']>0
                                               else str(route_source))
                                route_lines.append(f'Access route: {path}; {access["method"]}; {access["purpose"]}; '
                                                   f'{check}{credential_note}; source: {route_locator}')
                                try:
                                    route_refs=json.loads(access['credential_refs'] or '[]')
                                except (TypeError,ValueError):
                                    route_refs=[]
                                for reference in route_refs:
                                    file_path=self._credential_file_path(reference)
                                    if file_path:
                                        current_credential_lines.append(
                                            f'Credential file reference: {file_path}; route={path}; '
                                            f'source={route_locator}')
                            for credential in db.execute('''SELECT credential_type,status,checked_at,method,
                                    credential_ref,source,source_line
                                    FROM service_credentials WHERE domain=? AND kind=? AND name=?
                                    ORDER BY credential_id''',(self.domain,row['kind'],row['name'])):
                                check=('checked '+credential['checked_at'] if credential['checked_at']
                                       else 'not checked')
                                route_lines.append(f'Credential metadata: {credential["credential_type"]}; '
                                                    f'status={credential["status"]}; {check}; '
                                                   f'{credential["method"]}')
                                file_path=self._credential_file_path(credential['credential_ref'])
                                if file_path:
                                    credential_source=(f'{domain_root/credential["source"]}:{credential["source_line"]}'
                                                       if credential['source'] else 'catalogue record')
                                    current_credential_lines.append(
                                        f'Credential file reference: {file_path}; '
                                        f'type={credential["credential_type"]}; status={credential["status"]}; '
                                        f'{check}; source={credential_source}')
                            object_secret=db.execute('''SELECT secret_ref,secret_source FROM objects
                                WHERE domain=? AND kind=? AND name=?''',
                                (self.domain,row['kind'],row['name'])).fetchone()
                            if object_secret:
                                file_path=self._credential_file_path(object_secret['secret_ref'])
                                if file_path:
                                    secret_source=(f'{domain_root/object_secret["secret_source"]}'
                                                   if object_secret['secret_source'] else 'catalogue record')
                                    current_credential_lines.append(
                                        f'Credential file reference: {file_path}; source={secret_source}')
                            for fact in facts:
                                if fact['fact'] != 'credential_services':
                                    continue
                                service_name=fact['value'].strip()
                                for credential in db.execute('''SELECT credential_type,status,checked_at,
                                        method FROM service_credentials
                                        WHERE domain=? AND kind='service' AND name=? ORDER BY credential_id''',
                                        (self.domain,service_name)):
                                    check=('checked '+credential['checked_at'] if credential['checked_at']
                                           else 'not checked')
                                    route_lines.append(f'Related service credential metadata ({service_name}): '
                                        f'{credential["credential_type"]}; status={credential["status"]}; '
                                        f'{check}; {credential["method"]}')
                            for relation in db.execute('''SELECT source_kind,source_name,relation,target_domain,target_kind,target_name,
                                    target_address,status,detail,source,line FROM object_relationships
                                    WHERE domain=? AND ((source_kind=? AND source_name=?) OR
                                    (target_domain=? AND target_kind=? AND target_name=?))
                                    ORDER BY relation,target_name LIMIT 24''',
                                    (self.domain,row['kind'],row['name'],self.domain,row['kind'],row['name'])):
                                target=(f'{relation["target_domain"]}/{relation["target_kind"]}/'
                                        f'{relation["target_name"]}' if relation['target_name'] else
                                        relation['target_address'])
                                relation_source=domain_root/relation['source']
                                if relation['source_kind']==row['kind'] and relation['source_name']==row['name']:
                                    relationship_text=(f'{self.domain}/{row["kind"]}/{row["name"]} '
                                                       f'{relation["relation"]} {target}')
                                else:
                                    relationship_text=(f'{self.domain}/{relation["source_kind"]}/{relation["source_name"]} '
                                                       f'{relation["relation"]} {self.domain}/{row["kind"]}/{row["name"]}')
                                route_lines.append(f'Relationship: {relationship_text}; '
                                    f'status={relation["status"]}; {relation["detail"]}; '
                                    f'source: {relation_source}:{relation["line"]}')
                            for endpoint in db.execute('''SELECT fqdn,url,protocol,address,port,role,upstream,
                                    health_check,health_check_source,health_check_line,status,source,line FROM service_endpoints
                                    WHERE domain=? AND kind=? AND name=? ORDER BY endpoint_id''',
                                    (self.domain,row['kind'],row['name'])):
                                endpoint_source=domain_root/endpoint['source']
                                endpoint_value='; '.join(filter(None,(
                                    'fqdn='+endpoint['fqdn'] if endpoint['fqdn'] else '',
                                    'url='+endpoint['url'] if endpoint['url'] else '',
                                    'protocol='+endpoint['protocol'] if endpoint['protocol'] else '',
                                    'address='+endpoint['address'] if endpoint['address'] else '',
                                    'port='+str(endpoint['port']) if endpoint['port'] else '',
                                    'role='+endpoint['role'],
                                    'upstream='+endpoint['upstream'] if endpoint['upstream'] else '',
                                    'health='+endpoint['health_check'] if endpoint['health_check'] else '',
                                    'status='+endpoint['status'])))
                                health_source=endpoint['health_check_source'] or endpoint['source']
                                health_line=endpoint['health_check_line'] or endpoint['line']
                                health_note=(f'; health source: {domain_root/health_source}:{health_line}'
                                             if endpoint['health_check'] else '')
                                route_lines.append(f'Endpoint: {endpoint_value}; '
                                    f'source: {endpoint_source}:{endpoint["line"]}{health_note}')
                            if row['kind']=='device':
                                for interface in db.execute('''SELECT interface_name,description,mode,access_vlan,
                                        native_vlan,allowed_vlans,status,speed,channel_group,source,line
                                        FROM network_interfaces WHERE domain=? AND device_address=?
                                        ORDER BY interface_name LIMIT 12''',(self.domain,row['address'])):
                                    route_lines.append('Switch interface: '+', '.join(filter(None,(
                                        interface['interface_name'],interface['description'],interface['mode'],
                                        'access_vlan='+interface['access_vlan'] if interface['access_vlan'] else '',
                                        'native_vlan='+interface['native_vlan'] if interface['native_vlan'] else '',
                                        'allowed_vlans='+interface['allowed_vlans'] if interface['allowed_vlans'] else '',
                                        'status='+interface['status'] if interface['status'] else '',
                                        'speed='+interface['speed'] if interface['speed'] else '',
                                        'channel_group='+interface['channel_group'] if interface['channel_group'] else '')))
                                        +f'; source: {domain_root/interface["source"]}:{interface["line"]}')
                                for interface in db.execute('''SELECT interface_name,address,mask,subnet,helpers,acl,
                                        fhrp,source,line FROM network_l3_interfaces WHERE domain=? AND device_address=?
                                        ORDER BY interface_name LIMIT 12''',(self.domain,row['address'])):
                                    route_lines.append('L3 interface: '+', '.join(filter(None,(
                                        interface['interface_name'],interface['address'],interface['mask'],
                                        interface['subnet'],'helpers='+interface['helpers'] if interface['helpers'] else '',
                                        'acl='+interface['acl'] if interface['acl'] else '',
                                        'fhrp='+interface['fhrp'] if interface['fhrp'] else '')))
                                        +f'; source: {domain_root/interface["source"]}:{interface["line"]}')
                            links=[str(p) for key in ('readme','agents') if row[key]
                                   and (p:=domain_root/row[key]).is_relative_to(self.root) and p.is_file()]
                            routing='\n'+'\n'.join(route_lines) if route_lines else ''
                            hits.append(title+'\n'+evidence+routing+('\nREADME/AGENTS: '+'; '.join(links) if links else ''))
                            credential_lines_by_hit.append(list(dict.fromkeys(current_credential_lines)))
                        if len(hits)>=limit:
                            break
                    except (OSError,ValueError):
                        continue
                if hits or exact or len(query)<3:
                    results=[]
                    for hit, references in zip(hits,credential_lines_by_hit):
                        safe_hit=_safe_model_output(hit,credential_markers)
                        if references:
                            safe_hit = ('Credential file references (validated path metadata only; '
                                        'the files were not read):\n'+'\n'.join(references)+'\n\n'+safe_hit)
                        results.append(safe_hit)
                    return '\n\n'.join(results)
                escaped='"'+query.replace('"','""')+'"'
                rows=db.execute('''SELECT path FROM document_search JOIN sources ON sources.id=document_search.rowid
                    WHERE document_search MATCH ? AND domain=? ORDER BY rank LIMIT 100''',(escaped,self.domain))
                for row in rows:
                    try:
                        path=infra.inside(self.root,domain_root/row['path'],index=True)
                        if path.is_relative_to(base):
                            excerpt=self._excerpt(path,query,line=0)
                            if excerpt:
                                hits.append(excerpt)
                    except (OSError,ValueError):
                        continue
                    if len(hits)>=limit:
                        break
                return _safe_model_output('\n'.join(hits),credential_markers)
        except sqlite3.Error:
            return ''

    def status(self):
        try:
            with connection(self.data) as db:
                if self._boundary(db):
                    row=db.execute('SELECT status FROM state WHERE domain=?',(self.domain,)).fetchone()
                    if row:
                        return row['status']
        except sqlite3.Error:
            pass
        return 'not initialized'

    def search_scope(self,root,base,query,stopped,display_root):
        hits=self.lookup(query,base)
        if hits:
            return hits
        state=self.status()
        return f'[Catalogue index: {state}; bounded search in {base}]\n'+bounded_search(
            root,base,query,stopped,display_root)


def bounded_search(root,base,query,stopped=lambda:False,display_root=None):
    """Explicit local fallback; never refresh or recurse indefinitely."""
    root=Path(root).resolve()
    base=infra.inside(root,base,index=True)
    deadline=time.monotonic()+2
    files=0
    hits=[]
    query=query.strip()
    if not query or infra.literal_secret(query):
        raise ValueError('Specify a non-secret search term')
    for folder,dirs,names in os.walk(base,followlinks=False):
        current=Path(folder)
        dirs[:]=sorted(d for d in dirs if d.casefold() not in DOC_SKIP
                       and not infra.sensitive(d) and not infra.linked(current/d))
        for name in sorted(names):
            if stopped():
                raise KeyboardInterrupt('Search stopped')
            files+=1
            if files>500 or time.monotonic()>=deadline:
                return ('\n'.join(hits) or 'No matches in scanned files')+'\n[Scoped search limit; narrow the folder]'
            try:
                path=infra.inside(root,current/name,index=True)
                if not infra.eligible(path):
                    continue
                label=path.relative_to(display_root) if display_root else path
                text=infra.file_text(path)
                if text is not None:
                    for line,value in enumerate(text.splitlines(),1):
                        if query.casefold() in value.casefold() and not infra.literal_secret(value):
                            hits.append(f'{label}:{line}: {value[:360]}')
                            if len(hits)>=20:
                                return '\n'.join(hits)
            except (OSError,ValueError):
                continue
        if time.monotonic()>=deadline:
            return ('\n'.join(hits) or 'No matches in scanned files')+'\n[Scoped search limit; narrow the folder]'
    return '\n'.join(hits) or 'No matches in the selected folder'


def start_worker(data=DATA):
    if not (Path(data)/INVENTORY_FILE).is_file():
        return
    def worker():
        import logging
        log=logging.getLogger(__name__)
        previous=None
        while True:
            try:
                stamp=infra.stamp(Path(data)/INVENTORY_FILE)
                if stamp!=previous:
                    import_inventory(data)
                    previous=stamp
            except (OSError,ValueError,sqlite3.Error):
                log.exception('Infrastructure inventory import failed')
            try:
                rebuild(data)
            except (OSError,ValueError,sqlite3.Error):
                log.exception('Infrastructure document refresh failed')
            time.sleep(120)
    threading.Thread(target=worker, name='infra-index',daemon=True).start()


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data',type=Path,default=DATA)
    args=parser.parse_args()
    count=import_inventory(args.data)
    print(f'Inventory imported: {count} records')
    rebuild(args.data)


if __name__=='__main__':
    main()
