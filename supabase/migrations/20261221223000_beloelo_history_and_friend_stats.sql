-- Keep the known BeloElo rating after each rated game. Existing rows are
-- seeded at their current values; earlier ratings cannot be reconstructed.

create table if not exists public.beloelo_player_history (
  player_key text not null references public.beloelo_players (player_key) on delete cascade,
  game_count integer not null check (game_count >= 0),
  rating double precision not null,
  recorded_at timestamptz not null default now(),
  primary key (player_key, game_count)
);

create table if not exists public.beloelo_pair_history (
  player_a text not null references public.beloelo_players (player_key) on delete cascade,
  player_b text not null references public.beloelo_players (player_key) on delete cascade,
  game_count integer not null check (game_count >= 0),
  bonus double precision not null,
  recorded_at timestamptz not null default now(),
  primary key (player_a, player_b, game_count),
  constraint beloelo_pair_history_order_check check (player_a <= player_b)
);

alter table public.beloelo_player_history enable row level security;
alter table public.beloelo_pair_history enable row level security;
revoke all on table public.beloelo_player_history from anon, authenticated;
revoke all on table public.beloelo_pair_history from anon, authenticated;

insert into public.beloelo_player_history (player_key, game_count, rating, recorded_at)
select player_key, games, rating, updated_at
  from public.beloelo_players
on conflict (player_key, game_count) do nothing;

insert into public.beloelo_pair_history (player_a, player_b, game_count, bonus, recorded_at)
select player_a, player_b, games, bonus, now()
  from public.beloelo_pairs
on conflict (player_a, player_b, game_count) do nothing;

create or replace function public.record_beloelo_player_history()
returns trigger
language plpgsql
security definer
set search_path = ''
as $$
begin
  if tg_op = 'UPDATE'
     and new.games = old.games
     and new.rating = old.rating then
    return new;
  end if;

  insert into public.beloelo_player_history (player_key, game_count, rating, recorded_at)
  values (new.player_key, new.games, new.rating, new.updated_at)
  on conflict (player_key, game_count) do update
    set rating = excluded.rating,
        recorded_at = excluded.recorded_at;
  return new;
end;
$$;

create or replace function public.record_beloelo_pair_history()
returns trigger
language plpgsql
security definer
set search_path = ''
as $$
begin
  if tg_op = 'UPDATE'
     and new.games = old.games
     and new.bonus = old.bonus then
    return new;
  end if;

  insert into public.beloelo_pair_history
    (player_a, player_b, game_count, bonus, recorded_at)
  values (new.player_a, new.player_b, 0, 0, now())
  on conflict (player_a, player_b, game_count) do nothing;

  insert into public.beloelo_pair_history
    (player_a, player_b, game_count, bonus, recorded_at)
  values (new.player_a, new.player_b, new.games, new.bonus, now())
  on conflict (player_a, player_b, game_count) do update
    set bonus = excluded.bonus,
        recorded_at = excluded.recorded_at;
  return new;
end;
$$;

drop trigger if exists beloelo_player_history_after_change on public.beloelo_players;
create trigger beloelo_player_history_after_change
after insert or update on public.beloelo_players
for each row execute function public.record_beloelo_player_history();

drop trigger if exists beloelo_pair_history_after_change on public.beloelo_pairs;
create trigger beloelo_pair_history_after_change
after insert or update on public.beloelo_pairs
for each row execute function public.record_beloelo_pair_history();

revoke all on function public.record_beloelo_player_history() from public, anon, authenticated;
revoke all on function public.record_beloelo_pair_history() from public, anon, authenticated;

create or replace function public.beloelo_rating_history(p_user_id uuid)
returns table (game_count integer, rating double precision, recorded_at timestamptz)
language plpgsql
stable
security definer
set search_path = ''
as $$
declare
  v_uid uuid := auth.uid();
begin
  if v_uid is null or p_user_id is null then
    return;
  end if;

  if p_user_id <> v_uid and not exists (
    select 1
      from public.friendships f
     where f.status = 'accepted'
       and ((f.requester_id = v_uid and f.addressee_id = p_user_id)
         or (f.requester_id = p_user_id and f.addressee_id = v_uid))
  ) then
    return;
  end if;

  return query
  select h.game_count, h.rating, h.recorded_at
    from public.beloelo_player_history h
    join public.beloelo_players p on p.player_key = h.player_key
   where p.kind = 'human'
     and p.user_id = p_user_id
   order by h.game_count, h.recorded_at;
end;
$$;

create or replace function public.friends_pair_stats(
  p_friend_user_id uuid,
  p_last_n integer default 0
)
returns jsonb
language plpgsql
stable
security definer
set search_path = ''
as $$
declare
  v_uid uuid := auth.uid();
  v_player_a text;
  v_player_b text;
  v_games bigint := 0;
  v_wins bigint := 0;
  v_pair_bonus double precision := 0;
  v_pair_games integer := 0;
  v_history jsonb := '[]'::jsonb;
begin
  if v_uid is null
     or p_friend_user_id is null
     or p_friend_user_id = v_uid
     or p_last_n is null
     or p_last_n not in (0, 10, 20, 50) then
    return jsonb_build_object('error', 'forbidden');
  end if;

  if not exists (
    select 1
      from public.friendships f
     where f.status = 'accepted'
       and ((f.requester_id = v_uid and f.addressee_id = p_friend_user_id)
         or (f.requester_id = p_friend_user_id and f.addressee_id = v_uid))
  ) then
    return jsonb_build_object('error', 'forbidden');
  end if;

  v_player_a := least('user:' || v_uid::text, 'user:' || p_friend_user_id::text);
  v_player_b := greatest('user:' || v_uid::text, 'user:' || p_friend_user_id::text);

  with pair_games as (
    select distinct a.game_id, a.winner_team, a.my_team,
           greatest(a.played_at, b.played_at) as played_at
      from public.game_history a
      join public.game_history b on b.game_id = a.game_id
     where a.user_id = v_uid
       and b.user_id = p_friend_user_id
       and a.my_team = b.my_team
       and a.my_team is not null
  ),
  selected_games as (
    select *
      from pair_games
     order by played_at desc, game_id desc
     limit nullif(p_last_n, 0)
  )
  select count(*),
         count(*) filter (where winner_team = my_team)
    into v_games, v_wins
    from selected_games;

  select coalesce(bp.bonus, 0), coalesce(bp.games, 0)
    into v_pair_bonus, v_pair_games
    from (select 1) seed
    left join public.beloelo_pairs bp
      on bp.player_a = v_player_a and bp.player_b = v_player_b;

  select coalesce(
    jsonb_agg(
      jsonb_build_object(
        'games', recent.game_count,
        'bonus', recent.bonus,
        'recorded_at', recent.recorded_at
      ) order by recent.game_count
    ),
    '[]'::jsonb
  )
    into v_history
    from (
      select h.game_count, h.bonus, h.recorded_at
        from public.beloelo_pair_history h
       where h.player_a = v_player_a and h.player_b = v_player_b
       order by h.game_count desc
       limit nullif(p_last_n, 0)
    ) recent;

  return jsonb_build_object(
    'games', v_games,
    'wins', v_wins,
    'pair_bonus', v_pair_bonus,
    'pair_games', v_pair_games,
    'history', v_history
  );
end;
$$;

revoke all on function public.beloelo_rating_history(uuid) from public, anon;
revoke all on function public.friends_pair_stats(uuid, integer) from public, anon;
grant execute on function public.beloelo_rating_history(uuid) to authenticated;
grant execute on function public.friends_pair_stats(uuid, integer) to authenticated;
