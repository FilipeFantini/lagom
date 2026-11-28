-- Silver: the newest air-quality forecast for each city and hour, typed and
-- renamed. Bronze already keeps one row per (city, hour): a newer fetch replaces
-- the older one, and `fetched_at` says when. Pollen is null outside Europe, which
-- is expected, and is kept null.
--
-- `dlt_load_id` is the load that last wrote the row (see stg_open_meteo__previous_runs).
--
-- The air-quality model's UV index is `uv_index_cams`, so it cannot be mistaken
-- for the weather model's `uv_index`.

select
    city_id::text as city_id,
    valid_at::timestamptz as valid_at,
    fetched_at::timestamptz as fetched_at,
    _dlt_load_id::numeric(20, 8) as dlt_load_id,
    pm10::double precision as pm10_ugm3,
    pm2_5::double precision as pm2_5_ugm3,
    carbon_monoxide::double precision as carbon_monoxide_ugm3,
    nitrogen_dioxide::double precision as nitrogen_dioxide_ugm3,
    sulphur_dioxide::double precision as sulphur_dioxide_ugm3,
    ozone::double precision as ozone_ugm3,
    dust::double precision as dust_ugm3,
    uv_index::double precision as uv_index_cams,
    us_aqi::double precision as us_aqi,
    european_aqi::double precision as european_aqi,
    alder_pollen::double precision as alder_pollen_grains_m3,
    birch_pollen::double precision as birch_pollen_grains_m3,
    grass_pollen::double precision as grass_pollen_grains_m3,
    mugwort_pollen::double precision as mugwort_pollen_grains_m3,
    olive_pollen::double precision as olive_pollen_grains_m3,
    ragweed_pollen::double precision as ragweed_pollen_grains_m3
from {{ source('open_meteo', 'air_quality') }}
