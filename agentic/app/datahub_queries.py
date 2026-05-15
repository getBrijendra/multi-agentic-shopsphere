"""GraphQL queries against DataHub GMS (the context graph)."""

DATASET_FIELDS = """
  urn
  name
  platform { name }
  dataPlatformInstance { instanceId }
  properties { description }
  editableProperties { description }
  domain { domain { urn properties { name } } }
  ownership { owners { owner { __typename ... on CorpGroup { name properties { displayName } }
                                         ... on CorpUser { username } } } }
  tags { tags { tag { name properties { name } } } }
  glossaryTerms { terms { term { name properties { name definition } } } }
  schemaMetadata { fields { fieldPath nativeDataType description } }
  editableSchemaMetadata { editableSchemaFieldInfo { fieldPath description
      tags { tags { tag { name properties { name } } } }
      glossaryTerms { terms { term { name properties { name } } } } } }
  upstream: lineage(input: {direction: UPSTREAM, start: 0, count: 50}) {
      relationships { entity { urn } } }
  downstream: lineage(input: {direction: DOWNSTREAM, start: 0, count: 50}) {
      relationships { entity { urn } } }
"""

SEARCH_DATASETS = """
query($start: Int!, $count: Int!) {
  search(input: {type: DATASET, query: "*", start: $start, count: $count}) {
    total
    searchResults { entity { ... on Dataset { %s } } }
  }
}""" % DATASET_FIELDS

GET_DATASET = "query($urn: String!) { dataset(urn: $urn) { %s } }" % DATASET_FIELDS

GLOSSARY_TERMS = """
query {
  search(input: {type: GLOSSARY_TERM, query: "*", start: 0, count: 200}) {
    searchResults { entity { ... on GlossaryTerm { urn name properties { name definition } } } }
  }
}"""
