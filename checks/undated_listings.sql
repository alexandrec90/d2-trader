-- Measure for checks/undated-listings-survived.toml, run by psql in the stack's database.
-- It only reads. It judges the latest finished run of each job that reads Traderie's
-- listings, and only one started since #164 was merged, so a later good run clears a bad one.
with latest as (
    select distinct on (job) job, status, started_at, coalesce(detail, '') as detail
    from source_runs
    where job in ('rates', 'goods')
      and finished_at is not null
      and started_at > timestamptz '2026-12-27T15:59:58Z'
    order by job, started_at desc
),
judged as (
    -- A run stamps every listing it stores with its own start time.
    select latest.*, (
        select count(*) from listings
        where source = 'traderie' and last_seen_at = latest.started_at
    ) as stored
    from latest
)
select 'jobs_storing_listings = ' || count(*) from judged where status = 'ok' and stored > 0
union all
-- `KeyError: 'updated_at'` before #164, `ShapeChanged` ("... have no updated_at") since.
select 'jobs_ended_by_undated_listings = ' || count(*) from judged
where status = 'error' and position('updated_at' in detail) > 0
union all
select 'jobs_storing_nothing = ' || count(*) from judged where status = 'ok' and stored = 0
union all
select 'listings_stored = ' || coalesce(sum(stored), 0) from judged;
