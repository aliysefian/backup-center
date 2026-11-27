\set ON_ERROR_STOP on
create extension if not exists pg_trgm;
create table authors (id serial primary key, name text not null unique);
create table books (id serial primary key, author_id int not null references authors(id), title text not null, isbn text unique, price numeric(8,2) not null, published date);
create index books_title_trgm on books using gin (title gin_trgm_ops);
create table reviews (id serial primary key, book_id int not null references books(id) on delete cascade, rating int check (rating between 1 and 5), body text);
insert into authors (name) select 'Author ' || g || ' ' || :'which' from generate_series(1, 200) g;
insert into books (author_id, title, isbn, price, published)
  select 1 + (g % 200), 'Book ' || g || ' of ' || :'which', 'ISBN-' || :'which' || '-' || g, (g % 90) + 9.99, date '1990-01-01' + (g % 12000) from generate_series(1, 3000) g;
insert into reviews (book_id, rating, body) select 1 + (g % 3000), 1 + (g % 5), repeat('lorem ipsum ', 1 + g % 20) from generate_series(1, 8000) g;
