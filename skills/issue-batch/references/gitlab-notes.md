# GitLab notes for changing fetch-batch.py

Checked against git.drupalcode.org.

- `parent_id` in a listing URL is the global work item id, not the iid:
  `parent_id=281092` is `gid://gitlab/WorkItem/281092`, iid 3592187. Pass it as
  `hierarchyFilters: {parentIds: [...]}`.
- `related_merge_requests` also returns MRs that only mention the issue. An MR
  belongs to an item when its source branch starts with the iid, its title has
  the iid, or its description says "Closes <iid or URL>" (`belongs()`).
- The fork is no evidence either: MRs of many items share one fork, such as
  `issue/canvas-3592187`.
- `detailed_merge_status` is `draft_status` for every Draft MR. Read
  `has_conflicts` or the dry-run merge.
- The MR list endpoints leave out `head_pipeline`; read the single MR. Its
  `project_id` says where the pipeline's jobs are.
- `refs/merge-requests/<N>/head` can be fetched from the canonical remote, so
  no fork remote is needed to read an MR head.
- Work items use the REST `issues` endpoints; `work_items` endpoints are 404.
- GraphQL mutations are refused on git.drupalcode.org. Writes go through REST.
- To support another listing filter, add it to `parse_listing()` and
  `ARG_TYPES`, and compare the result count with the web listing.
