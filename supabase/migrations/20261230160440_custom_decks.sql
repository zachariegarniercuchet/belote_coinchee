-- Jeux de cartes personnalisés du mode entraînement.
--
-- Chaque compte connecté retrouve ses jeux sur tous ses appareils. Un invité
-- garde ses jeux dans le navigateur (localStorage) et ne peut pas écrire ici.
-- RLS : un compte ne lit, ne crée, ne modifie et ne supprime que ses lignes.
-- Un trigger valide le format (ids, noms, images) et plafonne à 20 jeux.

create table if not exists public.custom_decks (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null references auth.users (id) on delete cascade,
  deck_key text not null,
  name text not null,
  cards jsonb not null default '{}'::jsonb,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  constraint custom_decks_deck_key_check check (deck_key ~ '^[A-Za-z0-9_-]{1,48}$'),
  constraint custom_decks_name_check check (char_length(name) between 1 and 30),
  constraint custom_decks_cards_object_check check (jsonb_typeof(cards) = 'object'),
  constraint custom_decks_user_deck_key unique (user_id, deck_key)
);

create index if not exists custom_decks_user_created_idx
  on public.custom_decks (user_id, created_at);

create or replace function public.validate_custom_deck()
returns trigger
language plpgsql
security definer
set search_path = ''
as $$
declare
  allowed_cards constant text[] := array[
    'AS_PIQUE', 'AS_COEUR', 'AS_TREFLE', 'AS_CARREAU',
    'ROI_PIQUE', 'ROI_COEUR', 'ROI_TREFLE', 'ROI_CARREAU',
    'DAME_PIQUE', 'DAME_COEUR', 'DAME_TREFLE', 'DAME_CARREAU',
    'VALET_PIQUE', 'VALET_COEUR', 'VALET_TREFLE', 'VALET_CARREAU',
    'DIX_PIQUE', 'DIX_COEUR', 'DIX_TREFLE', 'DIX_CARREAU',
    'NEUF_PIQUE', 'NEUF_COEUR', 'NEUF_TREFLE', 'NEUF_CARREAU',
    'HUIT_PIQUE', 'HUIT_COEUR', 'HUIT_TREFLE', 'HUIT_CARREAU',
    'SEPT_PIQUE', 'SEPT_COEUR', 'SEPT_TREFLE', 'SEPT_CARREAU'
  ];
  v_key text;
  v_card jsonb;
  v_name_json jsonb;
  v_image_json jsonb;
  v_name text;
  v_image text;
  v_card_count integer;
  v_deck_count integer;
begin
  new.deck_key := btrim(coalesce(new.deck_key, ''));
  new.name := btrim(coalesce(new.name, ''));
  if new.deck_key !~ '^[A-Za-z0-9_-]{1,48}$' then
    raise exception 'identifiant de jeu invalide' using errcode = '22023';
  end if;
  if char_length(new.name) < 1 or char_length(new.name) > 30 then
    raise exception 'nom de jeu invalide' using errcode = '22023';
  end if;
  if new.cards is null or jsonb_typeof(new.cards) <> 'object' then
    raise exception 'cartes invalides' using errcode = '22023';
  end if;

  select count(*) into v_card_count from jsonb_object_keys(new.cards);
  if v_card_count < 1 or v_card_count > 32 then
    raise exception 'nombre de cartes invalide' using errcode = '22023';
  end if;

  for v_key in select jsonb_object_keys(new.cards) loop
    if not (v_key = any(allowed_cards)) then
      raise exception 'identifiant de carte invalide' using errcode = '22023';
    end if;
    v_card := new.cards -> v_key;
    if jsonb_typeof(v_card) <> 'object' then
      raise exception 'carte invalide' using errcode = '22023';
    end if;
    if exists (
      select 1
        from jsonb_object_keys(v_card) as fields(field_name)
       where fields.field_name not in ('name', 'image')
    ) then
      raise exception 'champ de carte invalide' using errcode = '22023';
    end if;

    v_name_json := v_card -> 'name';
    if v_name_json is not null and jsonb_typeof(v_name_json) <> 'null' then
      if jsonb_typeof(v_name_json) <> 'string' then
        raise exception 'nom de carte invalide' using errcode = '22023';
      end if;
      v_name := v_name_json #>> '{}';
      if char_length(v_name) > 24 then
        raise exception 'nom de carte trop long' using errcode = '22023';
      end if;
    else
      v_name := '';
    end if;

    v_image_json := v_card -> 'image';
    if v_image_json is not null and jsonb_typeof(v_image_json) <> 'null' then
      if jsonb_typeof(v_image_json) <> 'string' then
        raise exception 'image de carte invalide' using errcode = '22023';
      end if;
      v_image := v_image_json #>> '{}';
      if char_length(v_image) > 30000 then
        raise exception 'image de carte trop lourde' using errcode = '22023';
      end if;
      if v_image <> ''
         and v_image !~ '^data:image/(png|jpeg|webp|gif);base64,[A-Za-z0-9+/]+={0,2}$' then
        raise exception 'format image invalide' using errcode = '22023';
      end if;
    else
      v_image := '';
    end if;

    if btrim(v_name) = '' and v_image = '' then
      raise exception 'carte vide' using errcode = '22023';
    end if;
  end loop;

  if tg_op = 'INSERT' then
    perform pg_advisory_xact_lock(
      hashtext('custom_decks:' || new.user_id::text)
    );
    select count(*) into v_deck_count
      from public.custom_decks d
     where d.user_id = new.user_id;
    if v_deck_count >= 20 then
      raise exception '20 jeux personnalisés au maximum' using errcode = '54000';
    end if;
  end if;

  new.updated_at := now();
  return new;
end;
$$;

revoke all on function public.validate_custom_deck() from public, anon, authenticated;

drop trigger if exists validate_custom_deck on public.custom_decks;
create trigger validate_custom_deck
  before insert or update on public.custom_decks
  for each row execute function public.validate_custom_deck();

alter table public.custom_decks enable row level security;

drop policy if exists "custom_decks_select_own" on public.custom_decks;
create policy "custom_decks_select_own" on public.custom_decks
  for select to authenticated using ((select auth.uid()) = user_id);

drop policy if exists "custom_decks_insert_own" on public.custom_decks;
create policy "custom_decks_insert_own" on public.custom_decks
  for insert to authenticated with check ((select auth.uid()) = user_id);

drop policy if exists "custom_decks_update_own" on public.custom_decks;
create policy "custom_decks_update_own" on public.custom_decks
  for update to authenticated
  using ((select auth.uid()) = user_id)
  with check ((select auth.uid()) = user_id);

drop policy if exists "custom_decks_delete_own" on public.custom_decks;
create policy "custom_decks_delete_own" on public.custom_decks
  for delete to authenticated using ((select auth.uid()) = user_id);

revoke all on table public.custom_decks from anon, authenticated;
grant select, insert, update, delete on table public.custom_decks to authenticated;
