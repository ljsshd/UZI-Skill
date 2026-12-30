// Package db embeds the goose SQL migrations so tests and tooling can apply
// them without shelling out to goose.
package db

import (
	"embed"
	"io/fs"
	"sort"
)

//go:embed migrations/*.sql
var migrationsFS embed.FS

// MigrationFiles returns embedded migration paths sorted in version order
// (e.g. "migrations/0001_init.sql").
func MigrationFiles() ([]string, error) {
	files, err := fs.Glob(migrationsFS, "migrations/*.sql")
	if err != nil {
		return nil, err
	}
	sort.Strings(files)
	return files, nil
}

// MigrationSQL returns the raw contents of an embedded migration path.
func MigrationSQL(path string) ([]byte, error) {
	return migrationsFS.ReadFile(path)
}
