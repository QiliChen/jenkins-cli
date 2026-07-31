#!/bin/sh

set -eu

DATA_HOME=${XDG_DATA_HOME:-"$HOME/.local/share"}
CONFIG_HOME=${XDG_CONFIG_HOME:-"$HOME/.config"}
INSTALL_DIR="$DATA_HOME/jenkins-cli"
CONFIG_DIR="$CONFIG_HOME/jenkins-cli"
COMMAND_PATH="$HOME/.local/bin/jks"
PURGE=false

case "${1:-}" in
    "")
        ;;
    --purge)
        PURGE=true
        ;;
    *)
        echo "用法：./uninstall.sh [--purge]" >&2
        exit 2
        ;;
esac

if [ -L "$COMMAND_PATH" ]; then
    LINK_TARGET=$(readlink "$COMMAND_PATH")
    if [ "$LINK_TARGET" = "$INSTALL_DIR/jenkins_client.py" ]; then
        rm -f "$COMMAND_PATH"
    else
        echo "保留非本项目创建的链接：$COMMAND_PATH -> $LINK_TARGET"
    fi
elif [ -e "$COMMAND_PATH" ]; then
    echo "保留非本项目创建的文件：$COMMAND_PATH"
fi

rm -f \
    "$INSTALL_DIR/jenkins_client.py" \
    "$INSTALL_DIR/jenkins_menu.py" \
    "$INSTALL_DIR/README.md" \
    "$INSTALL_DIR/.env.example"
rmdir "$INSTALL_DIR" 2>/dev/null || true

if [ "$PURGE" = true ]; then
    rm -f \
        "$CONFIG_DIR/.env" \
        "$CONFIG_DIR/.env.tmp"
    rmdir "$CONFIG_DIR" 2>/dev/null || true
    echo "Jenkins CLI 和个人配置已删除。"
else
    echo "Jenkins CLI 已卸载。"
    echo "个人配置仍保留在：$CONFIG_DIR"
    echo "如需一并删除，请运行：./uninstall.sh --purge"
fi
