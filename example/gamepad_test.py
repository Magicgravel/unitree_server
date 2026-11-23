import pygame
import sys

pygame.init()
pygame.joystick.init()

joystick_count = pygame.joystick.get_count()
if joystick_count == 0:
    print("未检测到手柄")
    pygame.quit()
    sys.exit(1)

joystick = pygame.joystick.Joystick(0)
joystick.init()

print(f"已连接手柄: {joystick.get_name()} (index=0)")
print(
    f"摇杆数={joystick.get_numaxes()} 按钮数={joystick.get_numbuttons()} "
    f"HAT数={joystick.get_numhats()} 小球数={joystick.get_numballs()}"
)
print("按 Ctrl+C 退出")

clock = pygame.time.Clock()
button_names = ("A", "B", "X", "Y", "LB", "RB", "SELECT", "START", "LS", "RS")

try:
    while True:
        pygame.event.pump()

        buttons = [
            button_names[index] if index < len(button_names) else f"BUTTON_{index}"
            for index in range(joystick.get_numbuttons())
            if joystick.get_button(index)
        ]
        axes = [
            f"{index}:{joystick.get_axis(index):+.2f}"
            for index in range(joystick.get_numaxes())
        ]
        hats = [
            f"{index}:{joystick.get_hat(index)}"
            for index in range(joystick.get_numhats())
        ]
        balls = [
            f"{index}:{joystick.get_ball(index)}"
            for index in range(joystick.get_numballs())
        ]

        pressed = ", ".join(buttons) if buttons else "无"
        print(
            f"\r按下的按钮={pressed:<20} "
            f"摇杆轴=[{' '.join(axes)}] "
            f"HAT=[{' '.join(hats)}] 小球=[{' '.join(balls)}]",
            end="",
            flush=True,
        )

        clock.tick(50)
except KeyboardInterrupt:
    print("\n已退出")
finally:
    joystick.quit()
    pygame.joystick.quit()
    pygame.quit()

